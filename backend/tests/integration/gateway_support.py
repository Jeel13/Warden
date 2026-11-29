"""Support for gateway tests: an instrumented upstream, a demo world, raw ASGI calls."""

import asyncio
import json
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import unquote

import httpx

from app.policies.demo_seed import DEMO_POLICIES
from app.services.demo_seed import ENDPOINTS as REGISTRY_ENDPOINTS
from tests.integration.conftest import Tenant, issue_credential, register_agent

CONTEXT_PREFIX = "/internal/context/"


@dataclass
class Call:
    method: str
    path: str
    headers: dict[str, str]
    body: bytes

    @property
    def kind(self) -> str:
        return "context" if self.path.startswith(CONTEXT_PREFIX) else "business"


@dataclass
class UpstreamDouble:
    """Stands in for MerchantHub and records every call, split into context lookups and business calls."""

    calls: list[Call] = field(default_factory=list)
    contexts: dict[str, Any] = field(default_factory=dict)  # order id -> dict | int status | Exception
    business: Callable[[httpx.Request], httpx.Response] | None = None

    @property
    def business_calls(self) -> list[Call]:
        return [c for c in self.calls if c.kind == "business"]

    @property
    def context_calls(self) -> list[Call]:
        return [c for c in self.calls if c.kind == "context"]

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._handle)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        return as_stream(self._respond(request))

    def _respond(self, request: httpx.Request) -> httpx.Response:
        path = request.url.raw_path.decode()
        self.calls.append(Call(request.method, path, dict(request.headers), request.content))
        if path.startswith(CONTEXT_PREFIX):
            kind, _, ident = path[len(CONTEXT_PREFIX):].partition("/")
            behavior = self.contexts.get(ident, {
                "resource_type": "order" if kind == "orders" else "customer", "resource_id": ident,
                "owner_id": "customer_001", "status": "delivered", "refundable_amount_cents": 12000})
            if isinstance(behavior, Exception):
                raise behavior
            if isinstance(behavior, int):
                return httpx.Response(behavior, json={"error": {"code": "x"}})
            return httpx.Response(200, json=behavior)
        if self.business is not None:
            return self.business(request)
        return httpx.Response(200, json={"ok": True, "method": request.method, "path": path})


def json_response(status: int, payload, headers: dict[str, str] | None = None) -> httpx.Response:
    return httpx.Response(status, headers={"content-type": "application/json", **(headers or {})}, content=json.dumps(payload).encode())


def as_stream(response: httpx.Response) -> httpx.Response:
    """MockTransport responses are pre-read. Re-wrap the body as a stream, as a real transport delivers it."""
    body = response.content
    headers = {k: v for k, v in response.headers.items() if k.lower() != "content-length"}
    return httpx.Response(response.status_code, headers=headers, stream=httpx.ByteStream(body))


@dataclass
class GatewayWorld:
    tenant: Tenant
    service_id: str
    agents: dict[str, dict]
    tokens: dict[str, str]
    credentials: dict[str, dict]
    policies: dict[str, dict]


async def build_gateway_world(tenant: Tenant, settings) -> GatewayWorld:
    r = await tenant.post("/api/v1/services", {
        "name": "MerchantHub", "slug": "merchanthub", "upstream_base_url": settings.merchanthub_base_url,
        "auth_config": {"type": "bearer", "secret_ref": "env:MERCHANTHUB_SERVICE_CREDENTIAL"}})
    assert r.status_code == 201, r.text
    service_id = r.json()["id"]
    for definition in REGISTRY_ENDPOINTS:
        body = {k: v for k, v in definition.items() if v is not None}
        assert (await tenant.post(f"/api/v1/services/{service_id}/endpoints", body)).status_code == 201

    agents = {
        "scout": await register_agent(tenant, "independent", "Inventory Scout"),
        "assistant": await register_agent(tenant, "delegated", "Shopping Assistant"),
        "ops": await register_agent(tenant, "independent", "Ops Bot"),
        "picky": await register_agent(tenant, "independent", "Picky Bot"),
    }
    by_name = {"Inventory Scout": agents["scout"], "Shopping Assistant": agents["assistant"]}
    policies: dict[str, dict] = {}

    async def create(name, agent, ops, rules, agent_type):
        r = await tenant.post("/api/v1/policies", {
            "service_id": service_id, "name": name, "target": {"agent_ids": [agent["id"]], "operation_ids": ops, "agent_type": agent_type},
            "rules": rules})
        assert r.status_code == 201, r.text
        policies[name] = r.json()

    for name, _description, (agent_name, agent_type), ops, rules in DEMO_POLICIES:
        await create(name, by_name[agent_name], ops, rules, agent_type)
    always = [{"id": "open", "effect": "allow", "conditions": []}]
    await create("ops-read", agents["ops"], ["products.read", "orders.read", "orders.tracking", "customers.read"], always, "independent")
    await create("ops-refund", agents["ops"], ["orders.refund"], [
        {"id": "open", "effect": "allow", "conditions": []},
        {"id": "large", "effect": "review", "conditions": [{"field": "request.body.amount_cents", "op": "gt", "value": 5000}]}], "independent")
    await create("ops-delete-deny", agents["ops"], ["orders.delete"], [{"id": "stop", "effect": "deny", "conditions": []}], "independent")
    await create("picky-delivered-only", agents["picky"], ["orders.read"], [
        {"id": "delivered", "effect": "allow", "conditions": [{"field": "resource.attributes.status", "op": "eq", "value": "delivered"}]}], "independent")

    credentials, tokens = {}, {}
    for key, agent in agents.items():
        cred = await issue_credential(tenant, agent["id"])
        credentials[key], tokens[key] = cred, cred["token"]
    return GatewayWorld(tenant, service_id, agents, tokens, credentials, policies)


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def asgi_call(app, raw_path: bytes | None, *, method="GET", headers: dict[str, str] | None = None, body: bytes = b"",
                    root_path: str = "", path: str | None = None, query: bytes = b"", raw_path_value: Any = ...) -> tuple[int, dict, bytes]:
    """Drive the ASGI app with a hand-built scope, bypassing any client-side URL normalization."""
    scope: dict[str, Any] = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method, "scheme": "http",
        "path": path if path is not None else unquote((raw_path or b"").decode("latin-1")),
        "root_path": root_path, "query_string": query, "client": ("127.0.0.1", 50000), "server": ("testserver", 80),
        "headers": [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()] + [(b"host", b"testserver")],
        "state": {},
    }
    if raw_path_value is not ...:
        if raw_path_value is not None:
            scope["raw_path"] = raw_path_value
    elif raw_path is not None:
        scope["raw_path"] = raw_path
    sent: dict[str, Any] = {"body": b"", "status": None, "headers": {}}
    queue = [{"type": "http.request", "body": body, "more_body": False}]

    async def receive():
        return queue.pop(0) if queue else {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.start":
            sent["status"] = message["status"]
            sent["headers"] = {k.decode(): v.decode() for k, v in message["headers"]}
        elif message["type"] == "http.response.body":
            sent["body"] += message.get("body", b"")

    await app(scope, receive, send)
    return sent["status"], sent["headers"], sent["body"]


def error_of(response) -> dict:
    return response.json()["error"]


def j(body: bytes) -> dict:
    return json.loads(body)


async def settle() -> None:
    await asyncio.sleep(0)


__all__ = ["UpstreamDouble", "GatewayWorld", "build_gateway_world", "bearer", "asgi_call", "error_of", "j", "uuid"]
