import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.main import create_app
from tests.integration.conftest import run_command

pytestmark = pytest.mark.integration


async def test_organizations_schema(engine):
    async with engine.connect() as conn:
        cols = {
            r.column_name: (r.data_type, r.is_nullable)
            for r in await conn.execute(
                text("select column_name, data_type, is_nullable from information_schema.columns "
                     "where table_name = 'organizations'")
            )
        }
        tables = {
            r[0] for r in await conn.execute(
                text("select table_name from information_schema.tables where table_schema = 'public'")
            )
        }
        unique = (await conn.execute(
            text("select count(*) from pg_indexes where tablename = 'organizations' "
                 "and indexdef ilike '%unique%(slug)%'")
        )).scalar_one()
    assert cols == {
        "id": ("uuid", "NO"),
        "slug": ("character varying", "NO"),
        "name": ("character varying", "NO"),
        "created_at": ("timestamp with time zone", "NO"),
    }
    assert unique == 1
    assert tables == {"organizations", "alembic_version", "services", "endpoints", "audit_events",
                      "administrators", "admin_sessions", "agents", "credentials", "policies", "api_requests", "external_users",
                      "used_assertions", "consent_sessions", "customer_sessions", "delegations", "task_grants",
                      "endpoint_controls", "budget_reservations", "approvals", "demo_sessions", "demo_control"}


async def test_migration_is_repeatable(migrated_database):
    result = run_command("alembic", "upgrade", "head")
    assert result.returncode == 0, result.stderr


async def test_seed_is_idempotent(engine, migrated_database):
    async with engine.begin() as conn:
        await conn.execute(text("truncate organizations cascade"))
    first = run_command("app.cli", "seed")
    second = run_command("app.cli", "seed")
    assert first.returncode == 0 and "created" in first.stdout
    assert second.returncode == 0 and "already present" in second.stdout
    async with engine.connect() as conn:
        rows = (await conn.execute(text("select slug, name, created_at from organizations"))).all()
    assert len(rows) == 1
    assert rows[0].slug == "merchanthub-demo"
    assert rows[0].name == "MerchantHub Demo"
    assert rows[0].created_at.tzinfo is not None


async def test_readiness_succeeds_with_database(settings, engine):
    app = create_app(settings, engine=engine)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        r = await client.get("/health/ready")
    assert r.status_code == 200
    assert r.json() == {"status": "ready"}


async def test_readiness_fails_when_database_unreachable(settings):
    # Port 1 on loopback refuses connections immediately.
    dead = create_async_engine(
        "postgresql+psycopg://u:p@127.0.0.1:1/warden_test", connect_args={"connect_timeout": 1}
    )
    app = create_app(settings, engine=dead)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        r = await client.get("/health/ready")
    await dead.dispose()
    assert r.status_code == 503
    assert r.json()["error"]["code"] == "dependency_unavailable"
    assert "127.0.0.1" not in r.text


async def test_seed_registers_merchanthub_idempotently_and_reports_drift(engine, migrated_database):
    async with engine.begin() as conn:
        await conn.execute(text("truncate organizations cascade"))
    first = run_command("app.cli", "seed")
    second = run_command("app.cli", "seed")
    assert first.returncode == 0
    assert "registry: 9 created, 0 unchanged, 0 drifted" in first.stdout
    assert second.returncode == 0 and "registry: 0 created, 9 unchanged, 0 drifted" in second.stdout

    async with engine.connect() as conn:
        service = (await conn.execute(text("select slug, upstream_base_url, auth_config, enabled from services"))).one()
        rows = (await conn.execute(text(
            "select operation_id, method, path_template, risk_level, resource_context is not null as ctx, "
            "request_schema is not null as sch from endpoints order by operation_id"))).all()
    assert service.slug == "merchanthub" and service.upstream_base_url == "http://merchant-hub:9000"
    assert service.auth_config == {"type": "bearer", "secret_ref": "env:MERCHANTHUB_SERVICE_CREDENTIAL"}
    assert {r.operation_id: (r.method, r.path_template, r.risk_level) for r in rows} == {
        "products.read": ("GET", "/products", "low"),
        "inventory.read": ("GET", "/inventory", "low"),
        "orders.read": ("GET", "/orders/{order_id}", "low"),
        "orders.tracking": ("GET", "/orders/{order_id}/tracking", "low"),
        "orders.refund": ("POST", "/orders/{order_id}/refund", "high"),
        "orders.delete": ("DELETE", "/orders/{order_id}", "high"),
        "customers.read": ("GET", "/customers/{customer_id}", "medium"),
        "reports.read": ("GET", "/reports/revenue", "medium"),
    }
    assert {r.operation_id for r in rows if r.ctx} == {
        "orders.read", "orders.tracking", "orders.refund", "orders.delete", "customers.read"}
    assert {r.operation_id for r in rows if r.sch} == {"orders.refund"}

    # Drift: an existing record that differs from the seed is reported and left untouched.
    async with engine.begin() as conn:
        await conn.execute(text("update endpoints set risk_level = 'low' where operation_id = 'orders.refund'"))
    third = run_command("app.cli", "seed")
    assert third.returncode == 3
    assert "DRIFT (left unchanged): endpoint orders.refund" in third.stdout
    async with engine.connect() as conn:
        risk = (await conn.execute(text("select risk_level from endpoints where operation_id = 'orders.refund'"))).scalar_one()
    assert risk == "low"
