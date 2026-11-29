"""Helpers that drive the real consent flow through Warden's HTTP APIs (no direct SQL shortcuts)."""

import uuid
from dataclasses import dataclass

from httpx import ASGITransport, AsyncClient

from app.core.database import create_session_factory
from app.delegation.demo_seed import seed_endpoint_controls
from tests.integration.conftest import ORIGIN, Tenant, issue_credential
from tests.integration.gateway_support import bearer, build_gateway_world

DELEGATION_SCOPE = {
    "service_slug": "merchanthub",
    "operations": ["products.read", "orders.read", "orders.tracking", "orders.refund"],
    "limits": {"budget_cents": 20000, "max_amount_cents": 20000},
    "ttl_seconds": 3600,
}


@dataclass
class Customer:
    client: AsyncClient
    csrf: str
    subject: str

    def headers(self) -> dict[str, str]:
        return {"Origin": ORIGIN, "X-CSRF-Token": self.csrf}


async def world_with_controls(tenant: Tenant, settings, engine):
    world = await build_gateway_world(tenant, settings)
    async with create_session_factory(engine)() as s, s.begin():
        await seed_endpoint_controls(s, tenant.org_id)
    return world


def new_client(app) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://localhost")


async def bootstrap_token(tenant: Tenant, agent_id: str) -> str:
    return (await issue_credential(tenant, agent_id))["token"]


async def request_delegation(client: AsyncClient, token: str, **overrides) -> "httpx.Response":
    return await client.post("/api/v1/agent/delegation-requests", json={**DELEGATION_SCOPE, **overrides}, headers=bearer(token))


async def customer_login(app, consent_id: str | None, username: str, password: str, organization_slug: str | None = None):
    client = new_client(app)
    body = {"username": username, "password": password}
    if consent_id is not None:
        body["consent_session_id"] = consent_id
    if organization_slug is not None:
        body["organization_slug"] = organization_slug
    r = await client.post("/api/v1/customer/login", json=body, headers={"Origin": ORIGIN})
    return r, Customer(client, r.json().get("csrf_token", "") if r.status_code == 200 else "", username)


async def approve(customer: Customer, consent_id: str):
    view = await customer.client.get(f"/api/v1/customer/consents/{consent_id}")
    assert view.status_code == 200, view.text
    return await customer.client.post(f"/api/v1/customer/consents/{consent_id}/approve",
                                      json={"scope_hash": view.json()["scope_hash"]}, headers=customer.headers())


async def obtain_delegated_token(app, client: AsyncClient, token: str, hub, username="customer_001", **overrides) -> dict:
    """The full flow: agent request, customer sign-in and approval, agent pickup and code exchange."""
    r = await request_delegation(client, token, **overrides)
    assert r.status_code == 201, r.text
    consent_id = r.json()["id"]
    login, customer = await customer_login(app, consent_id, username, hub.passwords[username])
    assert login.status_code == 200, login.text
    decided = await approve(customer, consent_id)
    assert decided.status_code == 200, decided.text
    pickup = await client.get(f"/api/v1/agent/delegation-requests/{consent_id}", headers=bearer(token))
    code = pickup.json()["authorization_code"]
    exchanged = await client.post(f"/api/v1/agent/delegation-requests/{consent_id}/exchange", json={"code": code}, headers=bearer(token))
    assert exchanged.status_code == 201, exchanged.text
    return {"consent_id": consent_id, "customer": customer, **exchanged.json()}


async def create_task(client: AsyncClient, delegated_token: str, **body):
    payload = {"operations": ["orders.read", "orders.tracking", "orders.refund"], "resource_constraints": {"order": ["1042"]},
               "limits": {"budget_cents": 10000, "max_amount_cents": 10000}, "max_budget_operations": 1}
    payload.update(body)
    return await client.post("/api/v1/agent/task-grants", json=payload, headers=bearer(delegated_token))


__all__ = ["uuid"]
