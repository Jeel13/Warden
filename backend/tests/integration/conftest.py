import os
import subprocess
import sys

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
    """A fresh application per test, so the in-process login limiter starts empty."""
    return create_app(settings, engine)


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
