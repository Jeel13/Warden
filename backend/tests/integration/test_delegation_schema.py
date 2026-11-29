"""Database constraints for delegation, task, reservation and credential-purpose state."""

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from tests.integration.conftest import run_command

pytestmark = pytest.mark.integration


@pytest.fixture
async def conn(engine, migrated_database):
    async with engine.connect() as c:
        yield c
        await c.rollback()


async def ins(conn, sql, **p):
    await conn.execute(text(sql), p)


async def rejected(conn, sql, **p):
    with pytest.raises(IntegrityError):
        async with conn.begin_nested():
            await conn.execute(text(sql), p)


async def world(conn):
    o = uuid.uuid4()
    await ins(conn, "insert into organizations (id, slug, name) values (:o, :s, 'O')", o=o, s=f"o-{o.hex[:8]}")
    svc, agent, cred, user, cs, deleg = (uuid.uuid4() for _ in range(6))
    await ins(conn, "insert into services (id, organization_id, name, slug, upstream_base_url, auth_config) values (:i,:o,'S','svc','http://x','{}')", i=svc, o=o)
    await ins(conn, "insert into agents (id, organization_id, name, agent_type) values (:i, :o, 'A', 'delegated')", i=agent, o=o)
    await ins(conn, "insert into credentials (id, organization_id, agent_id, token_hash, expires_at, purpose) "
                    "values (:i, :o, :a, :h, now() + interval '1 hour', 'bootstrap')", i=cred, o=o, a=agent, h=uuid.uuid4().hex * 2)
    await ins(conn, "insert into external_users (id, organization_id, issuer, subject) values (:i, :o, 'iss', 'customer_001')", i=user, o=o)
    await ins(conn, "insert into consent_sessions (id, organization_id, agent_id, credential_id, service_id, scope, scope_hash, "
                    "requested_ttl_seconds, status, external_user_id, expires_at) values (:i,:o,:a,:c,:s,'{}',:h,3600,'approved',:u, now() + interval '1 hour')",
              i=cs, o=o, a=agent, c=cred, s=svc, h="a" * 64, u=user)
    await ins(conn, "insert into delegations (id, organization_id, agent_id, service_id, external_user_id, consent_session_id, operations, "
                    "resource_constraints, budget_cents, max_amount_cents, expires_at) values (:i,:o,:a,:s,:u,:c,'[]','{}',20000,20000, now() + interval '1 hour')",
              i=deleg, o=o, a=agent, s=svc, u=user, c=cs)
    return dict(o=o, svc=svc, agent=agent, cred=cred, user=user, cs=cs, deleg=deleg)


async def test_budget_counters_cannot_go_negative_or_exceed_the_budget(conn):
    w = await world(conn)
    for value in (-1, 20001):
        await rejected(conn, "update delegations set budget_used_cents = :v where id = :i", v=value, i=w["deleg"])
    await ins(conn, "update delegations set budget_used_cents = 20000 where id = :i", i=w["deleg"])  # exactly the budget is fine
    await rejected(conn, "update delegations set status = 'revoked' where id = :i", i=w["deleg"])  # revoked needs revoked_at
    await rejected(conn, "update delegations set status = 'expired', revoked_at = now() where id = :i", i=w["deleg"])


async def test_task_counters_are_bounded(conn):
    w = await world(conn)
    t = uuid.uuid4()
    await ins(conn, "insert into task_grants (id, organization_id, agent_id, delegation_id, service_id, operations, resource_constraints, "
                    "budget_cents, max_budget_operations, expires_at) values (:t,:o,:a,:d,:s,'[]','{}',10000,1, now() + interval '15 minutes')",
              t=t, o=w["o"], a=w["agent"], d=w["deleg"], s=w["svc"])
    for sql in ("update task_grants set budget_operations_used = 2 where id = :t", "update task_grants set budget_operations_used = -1 where id = :t",
                "update task_grants set budget_used_cents = 10001 where id = :t", "update task_grants set status = 'paused' where id = :t"):
        await rejected(conn, sql, t=t)


async def test_credential_purposes_and_bindings(conn):
    w = await world(conn)
    base = "insert into credentials (organization_id, agent_id, token_hash, expires_at, purpose, delegation_id, task_grant_id) values (:o, :a, :h, now() + interval '1 hour', :p, :d, :t)"
    h = lambda: uuid.uuid4().hex * 2  # noqa: E731
    await ins(conn, base, o=w["o"], a=w["agent"], h=h(), p="delegated", d=w["deleg"], t=None)
    for p, d, t in (("delegated", None, None), ("bootstrap", w["deleg"], None), ("independent", w["deleg"], None),
                    ("task", w["deleg"], None), ("superuser", None, None), ("delegated", uuid.uuid4(), None)):
        await rejected(conn, base, o=w["o"], a=w["agent"], h=h(), p=p, d=d, t=t)


async def test_cross_organization_bindings_are_rejected(conn):
    a, b = await world(conn), await world(conn)
    await rejected(conn, "insert into credentials (organization_id, agent_id, token_hash, expires_at, purpose, delegation_id) "
                         "values (:o, :a, :h, now() + interval '1 hour', 'delegated', :d)", o=b["o"], a=b["agent"], h="c" * 64, d=a["deleg"])
    await rejected(conn, "insert into task_grants (organization_id, agent_id, delegation_id, service_id, operations, resource_constraints, expires_at) "
                         "values (:o, :a, :d, :s, '[]', '{}', now() + interval '1 hour')", o=b["o"], a=b["agent"], d=a["deleg"], s=b["svc"])


async def test_reservations_are_unique_per_scope_and_positive(conn):
    w = await world(conn)
    req = uuid.uuid4()
    await ins(conn, "insert into api_requests (id, organization_id, agent_id, credential_id, http_method) values (:i, :o, :a, :c, 'POST')",
              i=req, o=w["o"], a=w["agent"], c=w["cred"])
    sql = ("insert into budget_reservations (organization_id, api_request_id, delegation_id, amount_cents, idempotency_scope, request_hash) "
           "values (:o, :r, :d, :amount, :scope, :h)")
    await ins(conn, sql, o=w["o"], r=req, d=w["deleg"], amount=2500, scope="s" * 64, h="h" * 64)
    req2 = uuid.uuid4()
    await ins(conn, "insert into api_requests (id, organization_id, agent_id, credential_id, http_method) values (:i, :o, :a, :c, 'POST')",
              i=req2, o=w["o"], a=w["agent"], c=w["cred"])
    await rejected(conn, sql, o=w["o"], r=req2, d=w["deleg"], amount=2500, scope="s" * 64, h="h" * 64)  # same scope
    await rejected(conn, sql, o=w["o"], r=req2, d=w["deleg"], amount=0, scope="t" * 64, h="h" * 64)


async def test_existing_credentials_were_migrated_by_agent_type(engine, migrated_database):
    async with engine.begin() as c:
        o = uuid.uuid4()
        await c.execute(text("insert into organizations (id, slug, name) values (:o, :s, 'O')"), {"o": o, "s": f"m-{o.hex[:8]}"})
        for kind in ("independent", "delegated"):
            a = uuid.uuid4()
            await c.execute(text("insert into agents (id, organization_id, name, agent_type) values (:i, :o, :n, :t)"), {"i": a, "o": o, "n": kind, "t": kind})
            await c.execute(text("insert into credentials (organization_id, agent_id, token_hash, expires_at, purpose) "
                                 "values (:o, :a, :h, now() + interval '1 hour', 'independent')"), {"o": o, "a": a, "h": uuid.uuid4().hex * 2})
        await c.execute(text("update credentials set purpose = 'independent' where organization_id = :o"), {"o": o})
    # Re-run the data step of the migration: downgrade below 0007 and upgrade again
    assert run_command("alembic", "downgrade", "0006").returncode == 0
    assert run_command("alembic", "upgrade", "head").returncode == 0
    async with engine.connect() as c:
        rows = (await c.execute(text("select a.agent_type, c.purpose from credentials c join agents a on a.id = c.agent_id "
                                     "where c.organization_id = :o order by a.agent_type"), {"o": o})).all()
    assert [tuple(r) for r in rows] == [("delegated", "bootstrap"), ("independent", "independent")]
