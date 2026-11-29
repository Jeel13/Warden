import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from merchant_hub.config import load_settings
from merchant_hub.database import create_engine, init_schema, session_factory
from merchant_hub.main import create_app
from merchant_hub.seed import seed

TEST_DATABASE = "merchanthub_test"


@pytest.fixture(scope="session")
def settings():
    s = load_settings()
    if s.merchanthub_db_name != TEST_DATABASE:
        pytest.exit(f"Refusing to run: MERCHANTHUB_DB_NAME must be {TEST_DATABASE}", returncode=2)
    return s


@pytest.fixture(scope="session")
async def engine(settings):
    eng = create_engine(settings)
    async with eng.begin() as conn:
        await conn.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
        await conn.execute(text("CREATE SCHEMA public"))
    await init_schema(eng)
    yield eng
    await eng.dispose()


@pytest.fixture(autouse=True)
async def fresh_data(engine, settings):
    async with engine.begin() as conn:
        await conn.execute(text("TRUNCATE refunds, orders, customers CASCADE"))
    async with session_factory(engine)() as session:
        await seed(session, settings)


@pytest.fixture
def credential(settings):
    return settings.merchanthub_service_credential.get_secret_value()


@pytest.fixture
def auth(credential):
    return {"Authorization": f"Bearer {credential}"}


@pytest.fixture
async def app(settings, engine):
    return create_app(settings, engine)


@pytest.fixture
async def client(app, auth):
    """Authenticated client acting as an independent (organization-level) caller."""
    async with AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://hub", headers=auth) as c:
        yield c


@pytest.fixture
async def anon(app):
    async with AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://hub") as c:
        yield c


def as_customer(customer_id: str) -> dict[str, str]:
    return {"X-Warden-Customer-Id": customer_id}
