import os
import subprocess
import sys

import httpx

import psycopg
import pytest

from app.core.config import load_settings
from app.core.database import create_engine, create_session_factory
from tests.integration.guard import TEST_DATABASE_NAME, UnsafeTestEnvironment, assert_safe_for_integration


@pytest.fixture(scope="session")
def settings():
    s = load_settings()
    try:
        assert_safe_for_integration(s)
    except UnsafeTestEnvironment as exc:
        pytest.exit(f"Refusing to run integration tests: {exc}", returncode=2)
    return s


@pytest.fixture(scope="session", autouse=True)
def development_upstream_blocked(settings):
    """No integration test may reach the development MerchantHub (the configured default origin), whatever
    transport or application it builds. Requests to that host or its addresses fail before any byte is sent.
    The isolated MerchantHub used by delegated tests listens on 127.0.0.1 with a random port and stays reachable."""
    import socket
    from urllib.parse import urlsplit
    origin = urlsplit(settings.merchanthub_base_url)
    blocked_hosts = {origin.hostname}
    try:
        blocked_hosts |= {info[4][0] for info in socket.getaddrinfo(origin.hostname, origin.port or 80)}
    except OSError:
        pass  # not resolvable here: nothing to reach
    blocked_hosts.discard("127.0.0.1")  # never block the in-process isolated servers
    blocked_hosts.discard("::1")
    blocked = {(h, origin.port) for h in blocked_hosts}
    original_async = httpx.AsyncHTTPTransport.handle_async_request
    original_sync = httpx.HTTPTransport.handle_request
    def check(request):
        if (request.url.host, request.url.port) in blocked:
            raise httpx.ConnectError(f"integration tests must not reach the development MerchantHub ({request.url.host})",
                                     request=request)
    async def guarded_async(self, request):
        check(request)
        return await original_async(self, request)
    def guarded_sync(self, request):
        check(request)
        return original_sync(self, request)
    httpx.AsyncHTTPTransport.handle_async_request = guarded_async
    httpx.HTTPTransport.handle_request = guarded_sync
    yield blocked
    httpx.AsyncHTTPTransport.handle_async_request = original_async
    httpx.HTTPTransport.handle_request = original_sync


@pytest.fixture(scope="session")
async def test_database(settings):
    """Reset the schema of the pre-provisioned warden_test database, as the runtime role.

    The database itself is created by `provision-databases --include-test-databases`.
    """
    try:
        conn = await psycopg.AsyncConnection.connect(
            dbname=TEST_DATABASE_NAME,
            user=settings.postgres_user,
            password=settings.postgres_password.get_secret_value(),
            host=settings.postgres_host,
            port=settings.postgres_port,
            autocommit=True,
            connect_timeout=5,
        )
    except psycopg.OperationalError:
        pytest.exit(
            "Cannot connect to warden_test. Run: docker compose run --rm backend-tools "
            "python -m app.cli provision-databases --include-test-databases",
            returncode=2,
        )
    async with conn:
        await conn.execute("DROP SCHEMA IF EXISTS public CASCADE")
        await conn.execute("CREATE SCHEMA public")
    return TEST_DATABASE_NAME


def run_command(*args: str) -> subprocess.CompletedProcess:
    """Run a CLI as documented: `alembic ...` directly, other tools as `python -m ...`."""
    command = list(args) if args[0] == "alembic" else [sys.executable, "-m", *args]
    return subprocess.run(command, capture_output=True, text=True, env=os.environ.copy(), timeout=60)


@pytest.fixture(scope="session")
async def migrated_database(test_database):
    result = run_command("alembic", "upgrade", "head")
    assert result.returncode == 0, result.stderr
    return test_database


@pytest.fixture(scope="session")
async def engine(settings, migrated_database):
    eng = create_engine(settings)
    yield eng
    await eng.dispose()


@pytest.fixture
async def session(engine):
    async with create_session_factory(engine)() as s:
        yield s


# ---------------------------------------------------------------------------------------------
# API-level fixtures (administrator sessions, tenants)
# ---------------------------------------------------------------------------------------------
import uuid  # noqa: E402
from dataclasses import dataclass  # noqa: E402

from httpx import ASGITransport, AsyncClient  # noqa: E402

from app.identity.models import Administrator  # noqa: E402
from app.identity.passwords import hash_password  # noqa: E402
from app.main import create_app  # noqa: E402
from app.organizations.models import Organization  # noqa: E402

ORIGIN = "http://127.0.0.1:5173"
PASSWORD = "correct-horse-battery-1"


@dataclass
class Tenant:
    org_id: uuid.UUID
    admin_id: uuid.UUID
    username: str
    client: AsyncClient
    csrf: str | None = None

    async def login(self, password: str = PASSWORD):
        r = await self.client.post("/api/v1/auth/login", json={"username": self.username, "password": password})
        if r.status_code == 200:
            self.csrf = r.json()["csrf_token"]
        return r

    def mutate_headers(self) -> dict[str, str]:
        return {"X-CSRF-Token": self.csrf or "", "Origin": ORIGIN}

    async def post(self, path, json=None, **kw):
        return await self.client.post(path, json=json, headers=self.mutate_headers(), **kw)

    async def patch(self, path, json=None):
        return await self.client.patch(path, json=json, headers=self.mutate_headers())


@pytest.fixture
async def app(settings, engine, migrated_database):
    """A fresh application per test, so the in-process login limiter starts empty.

    Its upstream transport refuses every request: a test that needs an upstream must override this
    fixture with a double or the isolated hub, so no test can ever reach the development MerchantHub.
    """
    return create_app(settings, engine, upstream_transport=httpx.MockTransport(_refuse_upstream))


def _refuse_upstream(request):
    raise httpx.ConnectError(f"integration tests must not reach {request.url.host}", request=request)


@pytest.fixture
def new_client(app):
    clients: list[AsyncClient] = []

    def make(origin: str | None = ORIGIN) -> AsyncClient:
        headers = {"Origin": origin} if origin else {}
        c = AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False),
                        base_url="http://localhost", headers=headers)
        clients.append(c)
        return c

    yield make


@pytest.fixture
async def make_tenant(app, engine, new_client):
    """Creates an organization with one administrator and a logged-in client."""

    async def make(logged_in: bool = True, enabled: bool = True) -> Tenant:
        async with create_session_factory(engine)() as s, s.begin():
            org = Organization(slug=f"t-{uuid.uuid4().hex[:10]}", name="Tenant")
            s.add(org)
            await s.flush()
            admin = Administrator(
                organization_id=org.id, username=f"adm{uuid.uuid4().hex[:8]}",
                password_hash=hash_password(PASSWORD), enabled=enabled,
            )
            s.add(admin)
            await s.flush()
            tenant = Tenant(org.id, admin.id, admin.username, new_client())
        if logged_in:
            assert (await tenant.login()).status_code == 200
        return tenant

    return make


async def register_agent(tenant: Tenant, agent_type: str = "independent", name: str | None = None) -> dict:
    r = await tenant.post("/api/v1/agents", {"name": name or f"agent-{uuid.uuid4().hex[:8]}", "agent_type": agent_type})
    assert r.status_code == 201, r.text
    return r.json()


async def issue_credential(tenant: Tenant, agent_id: str, **body) -> dict:
    r = await tenant.post(f"/api/v1/agents/{agent_id}/credentials", body)
    assert r.status_code == 201, r.text
    return r.json()


# ---------------------------------------------------------------------------------------------
# Policy helpers: a tenant with a registered MerchantHub-like service, two agents and endpoints
# ---------------------------------------------------------------------------------------------
SERVICE_AUTH = {"type": "bearer", "secret_ref": "env:MERCHANTHUB_SERVICE_CREDENTIAL"}
ORDER_CTX = {"resource_type": "order", "id_param": "order_id", "context_path": "/internal/context/orders/{order_id}"}
REFUND_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["amount_cents", "currency"],
    "properties": {"amount_cents": {"type": "integer", "minimum": 1, "maximum": 100000000},
                   "currency": {"type": "string", "enum": ["USD"]}},
}
ENDPOINTS = [
    ("products.read", "GET", "/products", None, None),
    ("orders.read", "GET", "/orders/{order_id}", ORDER_CTX, None),
    ("orders.refund", "POST", "/orders/{order_id}/refund", ORDER_CTX, REFUND_SCHEMA),
    ("orders.delete", "DELETE", "/orders/{order_id}", ORDER_CTX, None),
]


@dataclass
class PolicyWorld:
    tenant: Tenant
    service_id: str
    scout: dict
    assistant: dict


async def build_world(tenant: Tenant, settings) -> PolicyWorld:
    r = await tenant.post("/api/v1/services", {
        "name": "MerchantHub", "slug": "merchanthub", "upstream_base_url": settings.merchanthub_base_url,
        "auth_config": SERVICE_AUTH})
    assert r.status_code == 201, r.text
    service_id = r.json()["id"]
    for op, method, template, ctx_, schema in ENDPOINTS:
        body = {"operation_id": op, "method": method, "path_template": template, "risk_level": "low"}
        if ctx_:
            body["resource_context"] = ctx_
        if schema:
            body["request_schema"] = schema
        assert (await tenant.post(f"/api/v1/services/{service_id}/endpoints", body)).status_code == 201
    scout = await register_agent(tenant, "independent")
    assistant = await register_agent(tenant, "delegated")
    return PolicyWorld(tenant, service_id, scout, assistant)


def policy_body(world: PolicyWorld, agent=None, ops=("products.read",), rules=None, name=None, **extra) -> dict:
    return {
        "service_id": world.service_id, "name": name or f"policy-{uuid.uuid4().hex[:8]}",
        "target": {"agent_ids": [(agent or world.scout)["id"]], "operation_ids": list(ops)},
        "rules": rules if rules is not None else [{"id": "open", "effect": "allow", "conditions": []}],
        **extra,
    }


@pytest.fixture
async def world(make_tenant, settings):
    return await build_world(await make_tenant(), settings)


# ---------------------------------------------------------------------------------------------
# Real MerchantHub (isolated database) for delegated end-to-end tests
# ---------------------------------------------------------------------------------------------
@pytest.fixture(scope="session")
async def hub_server():
    from tests.integration.hub_harness import start_hub
    hub, server, task = await start_hub()
    yield hub
    server.should_exit = True
    await task
    await hub.engine.dispose()


@pytest.fixture
async def hub(hub_server):
    await hub_server.reset()
    return hub_server


@pytest.fixture
def hub_settings(settings, hub_server):
    return settings.model_copy(update={"merchanthub_base_url": hub_server.base_url})
