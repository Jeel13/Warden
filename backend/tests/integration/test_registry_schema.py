"""Database-level constraints, exercised directly so they hold even if service code is bypassed."""

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from tests.integration.conftest import run_command

pytestmark = pytest.mark.integration


async def new_org(conn, slug=None):
    org_id = uuid.uuid4()
    await conn.execute(
        text("insert into organizations (id, slug, name) values (:i, :s, 'Org')"),
        {"i": org_id, "s": slug or f"org-{org_id.hex[:8]}"},
    )
    return org_id


async def new_service(conn, org_id, slug="svc", **over):
    sid = uuid.uuid4()
    params = dict(i=sid, o=org_id, s=slug, t=5000)
    params.update(over)
    await conn.execute(
        text("insert into services (id, organization_id, name, slug, upstream_base_url, auth_config, timeout_ms) "
             "values (:i, :o, 'Svc', :s, 'http://x', '{}', :t)"),
        params,
    )
    return sid


async def new_endpoint(conn, org_id, service_id, op="a.read", method="GET", sig="GET /a", risk="low"):
    await conn.execute(
        text("insert into endpoints (organization_id, service_id, operation_id, method, path_template, "
             "route_signature, risk_level) values (:o, :s, :op, :m, '/a', :sig, :r)"),
        dict(o=org_id, s=service_id, op=op, m=method, sig=sig, r=risk),
    )


@pytest.fixture
async def conn(engine):
    async with engine.connect() as c:
        yield c
        await c.rollback()


async def rejected(conn, coro):
    with pytest.raises(IntegrityError):
        async with conn.begin_nested():
            await coro


async def test_valid_rows_accepted(conn):
    org = await new_org(conn)
    svc = await new_service(conn, org)
    await new_endpoint(conn, org, svc)


async def test_duplicate_slug_rejected_per_organization_only(conn):
    org1, org2 = await new_org(conn), await new_org(conn)
    await new_service(conn, org1, "same")
    await new_service(conn, org2, "same")  # other organization may reuse the slug
    await rejected(conn, new_service(conn, org1, "same"))


async def test_bad_slug_and_timeout_rejected(conn):
    org = await new_org(conn)
    await rejected(conn, new_service(conn, org, "Bad_Slug"))
    await rejected(conn, new_service(conn, org, "ok-slug", t=50))
    await rejected(conn, new_service(conn, org, "ok-slug2", t=10001))


async def test_endpoint_uniqueness_and_checks(conn):
    org = await new_org(conn)
    svc = await new_service(conn, org)
    await new_endpoint(conn, org, svc)
    await rejected(conn, new_endpoint(conn, org, svc, op="a.read", sig="GET /b"))  # duplicate operation id
    await rejected(conn, new_endpoint(conn, org, svc, op="b.read", sig="GET /a"))  # duplicate route
    await rejected(conn, new_endpoint(conn, org, svc, op="c.read", method="TRACE", sig="TRACE /c"))
    await rejected(conn, new_endpoint(conn, org, svc, op="d.read", sig="GET /d", risk="extreme"))
    await rejected(conn, new_endpoint(conn, org, svc, op="Bad Op", sig="GET /e"))


async def test_endpoint_cannot_reference_another_organizations_service(conn):
    org1, org2 = await new_org(conn), await new_org(conn)
    svc = await new_service(conn, org1)
    await rejected(conn, new_endpoint(conn, org2, svc))


async def test_migration_downgrade_and_upgrade(engine, migrated_database):
    down = run_command("alembic", "downgrade", "0009")
    assert down.returncode == 0, down.stderr
    async with engine.connect() as c:
        tables = {r[0] for r in await c.execute(text("select tablename from pg_tables where schemaname='public'"))}
    assert not tables & {"demo_sessions", "demo_control"} and "approvals" in tables
    down = run_command("alembic", "downgrade", "0008")
    assert down.returncode == 0, down.stderr
    async with engine.connect() as c:
        cols = {r[0] for r in await c.execute(text("select column_name from information_schema.columns where table_name='api_requests'"))}
        indexes = {r[0] for r in await c.execute(text("select indexname from pg_indexes where tablename='audit_events'"))}
    assert not cols & {"trace", "origin"}
    assert not indexes & {"ix_audit_events_org_request", "ix_audit_events_org_target"}
    down = run_command("alembic", "downgrade", "0007")
    assert down.returncode == 0, down.stderr
    async with engine.connect() as c:
        tables = {r[0] for r in await c.execute(text("select tablename from pg_tables where schemaname='public'"))}
    assert "approvals" not in tables and "delegations" in tables
    down = run_command("alembic", "downgrade", "0006")
    assert down.returncode == 0, down.stderr
    async with engine.connect() as c:
        tables = {r[0] for r in await c.execute(text("select tablename from pg_tables where schemaname='public'"))}
        cred_cols = {r[0] for r in await c.execute(text("select column_name from information_schema.columns where table_name='credentials'"))}
    assert "delegations" not in tables and "api_requests" in tables and "purpose" not in cred_cols
    down = run_command("alembic", "downgrade", "0005")
    assert down.returncode == 0, down.stderr
    async with engine.connect() as c:
        tables = {r[0] for r in await c.execute(text("select tablename from pg_tables where schemaname='public'"))}
    assert "api_requests" not in tables and "policies" in tables
    down = run_command("alembic", "downgrade", "0004")
    assert down.returncode == 0, down.stderr
    async with engine.connect() as c:
        tables = {r[0] for r in await c.execute(text("select tablename from pg_tables where schemaname='public'"))}
        cols = {r[0] for r in await c.execute(text("select column_name from information_schema.columns where table_name='audit_events'"))}
    assert "policies" not in tables and "agents" in tables and "details" not in cols
    down = run_command("alembic", "downgrade", "0002")
    assert down.returncode == 0, down.stderr
    async with engine.connect() as c:
        tables = {r[0] for r in await c.execute(text("select tablename from pg_tables where schemaname='public'"))}
    assert "services" in tables and "endpoints" in tables
    assert not tables & {"audit_events", "administrators", "admin_sessions", "agents", "credentials"}
    down = run_command("alembic", "downgrade", "0001")
    assert down.returncode == 0, down.stderr
    async with engine.connect() as c:
        tables = {r[0] for r in await c.execute(text("select tablename from pg_tables where schemaname='public'"))}
    assert "services" not in tables and "endpoints" not in tables
    up = run_command("alembic", "upgrade", "head")
    assert up.returncode == 0, up.stderr
