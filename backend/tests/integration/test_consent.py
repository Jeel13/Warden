"""Customer authentication, consent and code exchange against a real MerchantHub (isolated database)."""

import asyncio
import json
import logging
import uuid

import pytest
from sqlalchemy import text

from app.core.database import create_session_factory
from app.identity.authenticator import authenticate_agent
from app.main import create_app
from tests.integration.conftest import ORIGIN, issue_credential
from tests.integration.delegation_support import (
    DELEGATION_SCOPE, approve, bootstrap_token, customer_login, new_client, obtain_delegated_token, request_delegation,
    world_with_controls,
)
from tests.integration.gateway_support import bearer

pytestmark = pytest.mark.integration
R = "/api/v1/agent/delegation-requests"


@pytest.fixture
async def app(hub_settings, engine, migrated_database, hub):
    return create_app(hub_settings, engine)


@pytest.fixture
async def env(app, make_tenant, hub_settings, engine):
    tenant = await make_tenant()
    world = await world_with_controls(tenant, hub_settings, engine)
    client = new_client(app)
    token = await bootstrap_token(tenant, world.agents["assistant"]["id"])
    return tenant, world, client, token


async def principal_for(engine, token):
    async with create_session_factory(engine)() as s:
        return await authenticate_agent(s, f"Bearer {token}")


async def test_the_complete_flow_issues_a_delegated_credential(app, env, hub, engine):
    tenant, world, client, token = env
    result = await obtain_delegated_token(app, client, token, hub)
    p = await principal_for(engine, result["token"])
    assert (p.purpose, str(p.delegation_id)) == ("delegated", result["delegation_id"])
    async with engine.connect() as c:
        d = (await c.execute(text("select d.*, u.subject, u.issuer from delegations d join external_users u on u.id = d.external_user_id "
                                  "where d.id = :i"), {"i": uuid.UUID(result["delegation_id"])})).one()
        events = [r[0] for r in await c.execute(text("select event_type from audit_events where organization_id = :o order by created_at, id"),
                                                {"o": tenant.org_id})]
    assert (d.subject, d.issuer, d.status, d.budget_cents, d.max_amount_cents) == ("customer_001", "merchanthub-demo", "active", 20000, 20000)
    assert sorted(d.operations) == sorted(DELEGATION_SCOPE["operations"])
    for e in ("delegation.requested", "customer.login_succeeded", "consent.approved", "delegation.created", "delegation.code_issued"):
        assert e in events
    assert events.count("credential.issued") >= 1


@pytest.mark.parametrize("who", ["independent", "delegated_token", "none", "admin_cookie"])
async def test_only_bootstrap_credentials_can_request_delegation(app, env, hub, who):
    tenant, world, client, token = env
    if who == "independent":
        headers = bearer(world.tokens["scout"])
    elif who == "delegated_token":
        headers = bearer((await obtain_delegated_token(app, client, token, hub))["token"])
    elif who == "admin_cookie":
        headers = {"Origin": ORIGIN, "X-CSRF-Token": tenant.csrf}
        r = await tenant.client.post(R, json=DELEGATION_SCOPE, headers=headers)
        assert r.status_code == 401
        return
    else:
        headers = {}
    r = await client.post(R, json=DELEGATION_SCOPE, headers=headers)
    assert r.status_code == 401 and r.json()["error"]["code"] in ("invalid_credential", "unauthorized")


@pytest.mark.parametrize(
    "override,code",
    [
        ({"operations": ["orders.nope"]}, "invalid_scope"),
        ({"operations": ["orders.delete"]}, "scope_exceeded"),       # only a deny policy targets it: above the ceiling
        ({"operations": ["inventory.read"]}, "scope_exceeded"),      # no policy grants it to this agent
        ({"operations": ["orders.refund"], "limits": None}, "invalid_scope"),  # budget-consuming without limits
        ({"ttl_seconds": 86401}, "invalid_scope"), ({"ttl_seconds": 30}, "invalid_scope"),
        ({"service_slug": "otherservice"}, "invalid_scope"),
        ({"resource_constraints": {"customer": ["customer_001"]}, "operations": ["orders.read"]}, "invalid_scope"),
        ({"limits": {"budget_cents": 0, "max_amount_cents": 1}}, "invalid_scope"),
        ({"limits": {"budget_cents": 1.5, "max_amount_cents": 1}}, "invalid_scope"),
        ({"operations": ["orders.read", "orders.read"]}, "invalid_scope"),
    ],
)
async def test_requested_scopes_are_validated_against_registry_and_policy_ceiling(env, override, code):
    _, _, client, token = env
    body = {**DELEGATION_SCOPE, **override}
    body = {k: v for k, v in body.items() if v is not None}
    r = await client.post(R, json=body, headers=bearer(token))
    assert r.status_code in (409, 422) and r.json()["error"]["code"] == code, r.text


async def test_request_bodies_are_strict(env):
    _, _, client, token = env
    raw = json.dumps(DELEGATION_SCOPE)[:-1] + ', "ttl_seconds": 60}'
    r = await client.post(R, content=raw.encode(), headers={**bearer(token), "Content-Type": "application/json"})
    assert r.status_code == 422
    r = await client.post(R, json={**DELEGATION_SCOPE, "organization_id": str(uuid.uuid4())}, headers=bearer(token))
    assert r.status_code == 422


# ------------------------------------------------------------------ customer login
async def test_customer_login_failures_are_generic(app, env, hub, engine):
    _, _, client, token = env
    consent_id = (await request_delegation(client, token)).json()["id"]
    cases = [
        (consent_id, "customer_001", "wrong-password-123"),
        (consent_id, "nobody", hub.passwords["customer_001"]),
        (str(uuid.uuid4()), "customer_001", hub.passwords["customer_001"]),   # unknown consent session
    ]
    results = [(await customer_login(app, *c))[0] for c in cases]
    assert {r.status_code for r in results} == {401}
    assert len({json.dumps({k: v for k, v in r.json()["error"].items() if k != "request_id"}) for r in results}) == 1
    assert all("set-cookie" not in r.headers for r in results)


async def test_customer_login_needs_origin(app, env, hub):
    _, _, client, token = env
    consent_id = (await request_delegation(client, token)).json()["id"]
    c = new_client(app)
    r = await c.post("/api/v1/customer/login", json={"consent_session_id": consent_id, "username": "customer_001",
                                                     "password": hub.passwords["customer_001"]})
    assert r.status_code == 403


async def test_an_approved_consent_session_cannot_be_logged_into_again(app, env, hub):
    _, _, client, token = env
    result = await obtain_delegated_token(app, client, token, hub)
    r, _ = await customer_login(app, result["consent_id"], "customer_001", hub.passwords["customer_001"])
    assert r.status_code == 401


async def test_assertion_replay_is_rejected(app, env, hub, monkeypatch):
    _, _, client, token = env
    consent_id = (await request_delegation(client, token)).json()["id"]
    captured = {}
    original = app.state.identity.request_assertion

    async def capture(**kw):
        captured.setdefault("token", await original(**kw))
        return captured["token"]

    monkeypatch.setattr(app.state.identity, "request_assertion", capture)
    first, _ = await customer_login(app, consent_id, "customer_001", hub.passwords["customer_001"])
    second, _ = await customer_login(app, consent_id, "customer_001", hub.passwords["customer_001"])  # same assertion again
    assert (first.status_code, second.status_code) == (200, 401)


async def test_an_assertion_bound_to_another_consent_session_is_rejected(app, env, hub, monkeypatch):
    _, _, client, token = env
    a = (await request_delegation(client, token)).json()["id"]
    b = (await request_delegation(client, token)).json()["id"]
    original = app.state.identity.request_assertion

    async def substitute(**kw):  # an attacker obtains an assertion for consent A and presents it for consent B
        return await original(**{**kw, "consent_session_id": uuid.UUID(a)})

    monkeypatch.setattr(app.state.identity, "request_assertion", substitute)
    r, _ = await customer_login(app, b, "customer_001", hub.passwords["customer_001"])
    assert r.status_code == 401


async def test_the_customer_password_never_appears_in_audit_or_logs(app, env, hub, engine, caplog):
    tenant, _, client, token = env
    with caplog.at_level(logging.DEBUG):
        result = await obtain_delegated_token(app, client, token, hub)
        await customer_login(app, (await request_delegation(client, token)).json()["id"], "customer_001", "wrong-password-123")
    async with engine.connect() as c:
        dump = repr((await c.execute(text("select * from audit_events"))).all()) + repr((await c.execute(text("select * from consent_sessions"))).all())
    for secret in (hub.passwords["customer_001"], "wrong-password-123", result["token"], result["customer"].csrf):
        assert secret not in dump and secret not in caplog.text


# ------------------------------------------------------------------ consent viewing and decisions
async def test_consent_details_are_shown_only_to_the_bound_customer_session(app, env, hub, make_tenant):
    tenant, _, client, token = env
    a = (await request_delegation(client, token)).json()["id"]
    b = (await request_delegation(client, token)).json()["id"]
    _, cust_a = await customer_login(app, a, "customer_001", hub.passwords["customer_001"])
    view = await cust_a.client.get(f"/api/v1/customer/consents/{a}")
    assert view.status_code == 200
    body = view.json()
    assert body["agent"] == {"name": "Shopping Assistant", "agent_type": "delegated"} and body["service"]["slug"] == "merchanthub"
    assert body["limits"] == {"budget_cents": 20000, "max_amount_cents": 20000} and body["delegation_ttl_seconds"] == 3600
    assert (await cust_a.client.get(f"/api/v1/customer/consents/{b}")).status_code == 404  # substitution
    _, manager = await customer_login(app, None, "customer_001", hub.passwords["customer_001"], organization_slug=None)
    anon = new_client(app)
    assert (await anon.get(f"/api/v1/customer/consents/{a}")).status_code == 401
    assert (await anon.get(f"/api/v1/customer/consents/{a}", headers=bearer(token))).status_code == 401  # agents cannot view or approve
    assert (await tenant.client.get(f"/api/v1/customer/consents/{a}")).status_code == 401  # nor administrators


async def test_decisions_need_csrf_origin_and_the_displayed_scope(app, env, hub, engine):
    _, _, client, token = env
    consent_id = (await request_delegation(client, token)).json()["id"]
    _, cust = await customer_login(app, consent_id, "customer_001", hub.passwords["customer_001"])
    scope_hash = (await cust.client.get(f"/api/v1/customer/consents/{consent_id}")).json()["scope_hash"]
    url = f"/api/v1/customer/consents/{consent_id}/approve"
    assert (await cust.client.post(url, json={"scope_hash": scope_hash}, headers={"Origin": ORIGIN})).status_code == 403
    assert (await cust.client.post(url, json={"scope_hash": scope_hash}, headers={"X-CSRF-Token": cust.csrf})).status_code == 403
    assert (await cust.client.post(url, json={"scope_hash": "0" * 64}, headers=cust.headers())).status_code == 409
    assert (await client.post(url, json={"scope_hash": scope_hash}, headers=bearer(token))).status_code == 401  # the agent cannot approve
    assert (await cust.client.post(url, json={"scope_hash": scope_hash}, headers=cust.headers())).status_code == 200
    assert (await cust.client.post(url, json={"scope_hash": scope_hash}, headers=cust.headers())).status_code == 409  # once
    async with engine.connect() as c:
        assert (await c.execute(text("select count(*) from delegations where consent_session_id = :i"), {"i": uuid.UUID(consent_id)})).scalar_one() == 1


async def test_rejection_is_final_and_yields_no_code(app, env, hub, engine):
    _, _, client, token = env
    consent_id = (await request_delegation(client, token)).json()["id"]
    _, cust = await customer_login(app, consent_id, "customer_001", hub.passwords["customer_001"])
    scope_hash = (await cust.client.get(f"/api/v1/customer/consents/{consent_id}")).json()["scope_hash"]
    r = await cust.client.post(f"/api/v1/customer/consents/{consent_id}/reject", json={"scope_hash": scope_hash}, headers=cust.headers())
    assert r.status_code == 200 and r.json()["status"] == "rejected"
    assert (await cust.client.post(f"/api/v1/customer/consents/{consent_id}/approve", json={"scope_hash": scope_hash}, headers=cust.headers())).status_code == 409
    pickup = await client.get(f"{R}/{consent_id}", headers=bearer(token))
    assert pickup.json()["status"] == "rejected" and "authorization_code" not in pickup.json()
    r = await client.post(f"{R}/{consent_id}/exchange", json={"code": "wdc_" + "A" * 43}, headers=bearer(token))
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_grant"


async def test_current_entitlements_cap_what_can_be_approved(app, env, hub, engine):
    _, _, client, token = env
    await hub.sql("update customers set refunds_enabled = false where id = 'customer_001'")
    consent_id = (await request_delegation(client, token)).json()["id"]
    _, cust = await customer_login(app, consent_id, "customer_001", hub.passwords["customer_001"])
    r = await approve(cust, consent_id)
    assert r.status_code == 409 and r.json()["error"]["code"] == "entitlement_insufficient"
    async with engine.connect() as c:
        assert (await c.execute(text("select status from consent_sessions where id = :i"), {"i": uuid.UUID(consent_id)})).scalar_one() == "pending"


async def test_expired_consent_sessions_cannot_be_approved(app, env, hub, engine):
    _, _, client, token = env
    consent_id = (await request_delegation(client, token)).json()["id"]
    _, cust = await customer_login(app, consent_id, "customer_001", hub.passwords["customer_001"])
    scope_hash = (await cust.client.get(f"/api/v1/customer/consents/{consent_id}")).json()["scope_hash"]
    async with engine.begin() as c:
        await c.execute(text("update consent_sessions set created_at = now() - interval '2 hours', expires_at = now() - interval '1 second' where id = :i"),
                        {"i": uuid.UUID(consent_id)})
    r = await cust.client.post(f"/api/v1/customer/consents/{consent_id}/approve", json={"scope_hash": scope_hash}, headers=cust.headers())
    assert r.status_code == 409


# ------------------------------------------------------------------ code pickup and exchange
async def approved_request(app, env, hub):
    _, _, client, token = env
    consent_id = (await request_delegation(client, token)).json()["id"]
    _, cust = await customer_login(app, consent_id, "customer_001", hub.passwords["customer_001"])
    assert (await approve(cust, consent_id)).status_code == 200
    return consent_id


async def test_codes_are_delivered_only_to_the_initiating_credential(app, env, hub):
    tenant, world, client, token = env
    consent_id = await approved_request(app, env, hub)
    other_cred = await bootstrap_token(tenant, world.agents["assistant"]["id"])  # same agent, other credential
    for t in (other_cred, world.tokens["scout"]):
        r = await client.get(f"{R}/{consent_id}", headers=bearer(t))
        assert r.status_code in (401, 404) and "authorization_code" not in r.text
    assert (await new_client(app).get(f"{R}/{consent_id}")).status_code == 401  # no unauthenticated polling
    r = await client.get(f"{R}/{consent_id}", headers=bearer(token))
    assert r.status_code == 200 and r.json()["authorization_code"].startswith("wdc_") and r.headers["cache-control"] == "no-store"


async def test_code_exchange_is_single_use_and_bound(app, env, hub, engine):
    tenant, world, client, token = env
    consent_id = await approved_request(app, env, hub)
    code = (await client.get(f"{R}/{consent_id}", headers=bearer(token))).json()["authorization_code"]
    other_cred = await bootstrap_token(tenant, world.agents["assistant"]["id"])
    for t in (other_cred,):
        r = await client.post(f"{R}/{consent_id}/exchange", json={"code": code}, headers=bearer(t))
        assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_grant"
    assert (await client.post(f"{R}/{consent_id}/exchange", json={"code": code}, headers=bearer(world.tokens["scout"]))).status_code == 401
    assert (await client.post(f"{R}/{consent_id}/exchange", json={"code": "wdc_" + "B" * 43}, headers=bearer(token))).status_code == 400
    ok = await client.post(f"{R}/{consent_id}/exchange", json={"code": code}, headers=bearer(token))
    assert ok.status_code == 201 and ok.json()["purpose"] == "delegated"
    replay = await client.post(f"{R}/{consent_id}/exchange", json={"code": code}, headers=bearer(token))
    assert replay.status_code == 400
    assert "authorization_code" not in (await client.get(f"{R}/{consent_id}", headers=bearer(token))).json()  # no new codes after exchange
    async with engine.connect() as c:
        stored = (await c.execute(text("select code_hash from consent_sessions where id = :i"), {"i": uuid.UUID(consent_id)})).scalar_one()
        dump = repr((await c.execute(text("select * from consent_sessions"))).all()) + repr((await c.execute(text("select * from audit_events"))).all())
    assert stored is None and code not in dump


async def test_a_new_pickup_replaces_the_previous_code(app, env, hub):
    _, _, client, token = env
    consent_id = await approved_request(app, env, hub)
    old = (await client.get(f"{R}/{consent_id}", headers=bearer(token))).json()["authorization_code"]
    new = (await client.get(f"{R}/{consent_id}", headers=bearer(token))).json()["authorization_code"]
    assert old != new
    assert (await client.post(f"{R}/{consent_id}/exchange", json={"code": old}, headers=bearer(token))).status_code == 400
    assert (await client.post(f"{R}/{consent_id}/exchange", json={"code": new}, headers=bearer(token))).status_code == 201


async def test_expired_codes_are_rejected(app, env, hub, engine):
    _, _, client, token = env
    consent_id = await approved_request(app, env, hub)
    code = (await client.get(f"{R}/{consent_id}", headers=bearer(token))).json()["authorization_code"]
    async with engine.begin() as c:
        await c.execute(text("update consent_sessions set code_expires_at = now() - interval '1 second' where id = :i"), {"i": uuid.UUID(consent_id)})
    assert (await client.post(f"{R}/{consent_id}/exchange", json={"code": code}, headers=bearer(token))).status_code == 400


async def test_concurrent_exchanges_issue_exactly_one_credential(app, env, hub, engine):
    _, _, client, token = env
    consent_id = await approved_request(app, env, hub)
    code = (await client.get(f"{R}/{consent_id}", headers=bearer(token))).json()["authorization_code"]
    results = await asyncio.gather(*[client.post(f"{R}/{consent_id}/exchange", json={"code": code}, headers=bearer(token)) for _ in range(8)])
    assert sorted(r.status_code for r in results) == [201] + [400] * 7
    async with engine.connect() as c:
        n = (await c.execute(text("select count(*) from credentials where purpose = 'delegated' and delegation_id = "
                                  "(select id from delegations where consent_session_id = :i)"), {"i": uuid.UUID(consent_id)})).scalar_one()
    assert n == 1


# ------------------------------------------------------------------ revocation and administration
async def test_customers_revoke_their_own_delegations_only(app, env, hub, engine):
    tenant, _, client, token = env
    result = await obtain_delegated_token(app, client, token, hub)
    _, other = await customer_login(app, None, "customer_002", hub.passwords["customer_002"], organization_slug=(await _slug(engine, tenant)))
    assert (await other.client.get("/api/v1/customer/delegations")).json() == []
    r = await other.client.post(f"/api/v1/customer/delegations/{result['delegation_id']}/revoke", headers=other.headers())
    assert r.status_code == 404
    _, owner = await customer_login(app, None, "customer_001", hub.passwords["customer_001"], organization_slug=(await _slug(engine, tenant)))
    listed = (await owner.client.get("/api/v1/customer/delegations")).json()
    assert [d["id"] for d in listed] == [result["delegation_id"]] and listed[0]["subject"] == "customer_001"
    assert (await owner.client.post(f"/api/v1/customer/delegations/{result['delegation_id']}/revoke", headers={"Origin": ORIGIN})).status_code == 403
    r = await owner.client.post(f"/api/v1/customer/delegations/{result['delegation_id']}/revoke", headers=owner.headers())
    assert r.status_code == 200 and r.json()["status"] == "revoked" and r.json()["revoked_by"] == "customer"
    async with create_session_factory(engine)() as s:
        with pytest.raises(Exception):
            await authenticate_agent(s, f"Bearer {result['token']}")


async def _slug(engine, tenant):
    async with engine.connect() as c:
        return (await c.execute(text("select slug from organizations where id = :i"), {"i": tenant.org_id})).scalar_one()


async def test_administrators_see_and_revoke_only_their_organizations_delegations(app, env, hub, make_tenant, engine):
    tenant, _, client, token = env
    result = await obtain_delegated_token(app, client, token, hub)
    other = await make_tenant()
    assert (await other.client.get("/api/v1/delegations")).json() == []
    assert (await other.client.get(f"/api/v1/delegations/{result['delegation_id']}")).status_code == 404
    assert (await other.post(f"/api/v1/delegations/{result['delegation_id']}/revoke")).status_code == 404
    listed = (await tenant.client.get("/api/v1/delegations")).json()
    assert [d["id"] for d in listed] == [result["delegation_id"]]
    assert (await tenant.client.post(f"/api/v1/delegations/{result['delegation_id']}/revoke", headers={"Origin": ORIGIN})).status_code == 403
    r = await tenant.post(f"/api/v1/delegations/{result['delegation_id']}/revoke")
    assert r.status_code == 200 and r.json()["revoked_by"] == "admin"
    assert (await tenant.post(f"/api/v1/delegations/{result['delegation_id']}/revoke")).status_code == 409
    assert (await client.get("/api/v1/delegations", headers=bearer(result["token"]))).status_code == 401  # agents are not admins
