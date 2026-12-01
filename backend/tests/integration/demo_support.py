"""Shared fixtures for the hosted judge demonstration tests (Specification 10): a demo-enabled Warden seeded like
`app.cli seed` plus `demo-init`, against the real isolated MerchantHub of the test harness."""
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text, update
from app.core.database import create_session_factory
from app.delegation.demo_seed import seed_endpoint_controls
from app.demo.accesscode import hash_code
from app.demo.models import DemoControl, DemoSession
from app.identity.models import Administrator
from app.main import create_app
from app.organizations.models import Organization
from app.organizations.seed import DEMO_ORG_SLUG, seed_demo_organization
from app.policies.demo_seed import seed_demo_policies
from app.services.demo_seed import seed_merchanthub
from tests.integration.conftest import ORIGIN

CODE = "judge-access-code-1"
S = "/api/v1/demo/session"


@pytest.fixture
async def demo_settings(hub_settings):
    return hub_settings.model_copy(update={"demo_enabled": True, "admin_allowed_origins": ORIGIN})


@pytest.fixture
async def app(demo_settings, engine, migrated_database, hub):
    async with create_session_factory(engine)() as s:  # the seeders manage their own savepoints, as in app.cli._seed
        await s.execute(text("delete from demo_sessions"))
        await seed_demo_organization(s)
        org = await s.scalar(select(Organization.id).where(Organization.slug == DEMO_ORG_SLUG))
        await s.execute(text("update services set upstream_base_url = :u where organization_id = :o"),
                        {"u": demo_settings.merchanthub_base_url, "o": org})
        await seed_merchanthub(s, org, demo_settings.merchanthub_base_url)
        await seed_demo_policies(s, org, default_ttl_seconds=86400, max_ttl_seconds=604800)
        await seed_endpoint_controls(s, org)
        await s.commit()
    async with create_session_factory(engine)() as s, s.begin():
        await s.execute(text("update agents set status = 'active' where organization_id = :o"), {"o": org})
        if await s.scalar(select(Administrator).where(Administrator.username == "demo-operator")) is None:
            s.add(Administrator(organization_id=org, username="demo-operator", password_hash="!no-login", enabled=False))
        await s.execute(update(DemoControl).where(DemoControl.id == 1).values(access_code_hash=hash_code(CODE)))
    return create_app(demo_settings, engine)


def client(app):
    return AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://localhost",
                       headers={"Origin": ORIGIN})


async def acquire(c, code=CODE):
    return await c.post(S, json={"access_code": code})


async def row(engine, session_id):
    async with engine.connect() as c:
        return (await c.execute(select(DemoSession).where(DemoSession.id == session_id))).one()


async def live(app):
    async with app.state.session_factory() as s:
        return await s.scalar(select(DemoSession).where(DemoSession.status.in_(("provisioning", "active"))))
