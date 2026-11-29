"""Database constraints for the identity and audit tables, exercised directly."""

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

pytestmark = pytest.mark.integration
HASH = "a" * 64


@pytest.fixture
async def conn(engine):
    async with engine.connect() as c:
        yield c
        await c.rollback()


async def org(conn):
    oid = uuid.uuid4()
    await conn.execute(text("insert into organizations (id, slug, name) values (:i, :s, 'O')"),
                       {"i": oid, "s": f"o-{oid.hex[:8]}"})
    return oid


async def rejected(conn, sql, **params):
    with pytest.raises(IntegrityError):
        async with conn.begin_nested():
            await conn.execute(text(sql), params)


async def agent(conn, o, name="a", **over):
    aid = uuid.uuid4()
    p = dict(i=aid, o=o, n=name, t="independent", s="active")
    p.update(over)
    await conn.execute(text("insert into agents (id, organization_id, name, agent_type, status) values (:i,:o,:n,:t,:s)"), p)
    return aid


async def test_agents_constraints(conn):
    o1, o2 = await org(conn), await org(conn)
    await agent(conn, o1, "same")
    await agent(conn, o2, "same")  # other organization may reuse the name
    ins = "insert into agents (organization_id, name, agent_type, status) values (:o, :n, :t, :s)"
    await rejected(conn, ins, o=o1, n="same", t="independent", s="active")
    await rejected(conn, ins, o=o1, n="x", t="human", s="active")
    await rejected(conn, ins, o=o1, n="y", t="independent", s="deleted")
    await rejected(conn, ins, o=o1, n="", t="independent", s="active")
    await rejected(conn, ins, o=o1, n="z" * 101, t="independent", s="active")


async def test_credentials_constraints(conn):
    o1, o2 = await org(conn), await org(conn)
    a1 = await agent(conn, o1)
    ins = ("insert into credentials (organization_id, agent_id, token_hash, expires_at, purpose) "
           "values (:o, :a, :h, now() + interval '1 hour', 'independent')")
    await conn.execute(text(ins), dict(o=o1, a=a1, h=HASH))
    await rejected(conn, ins, o=o1, a=a1, h=HASH)  # duplicate hash
    await rejected(conn, ins, o=o1, a=a1, h="short")  # not a SHA-256 hex length
    await rejected(conn, ins, o=o2, a=a1, h="b" * 64)  # agent belongs to another organization
    await rejected(conn, "insert into credentials (organization_id, agent_id, token_hash, expires_at, purpose) "
                         "values (:o, :a, :h, now() - interval '1 hour', 'independent')", o=o1, a=a1, h="c" * 64)


async def test_admin_and_session_constraints(conn):
    o1, o2 = await org(conn), await org(conn)
    ins = "insert into administrators (organization_id, username, password_hash) values (:o, :u, 'x')"
    uname = f"admin{uuid.uuid4().hex[:6]}"
    await conn.execute(text(ins), dict(o=o1, u=uname))
    await rejected(conn, ins, o=o2, u=uname)  # username unique
    await rejected(conn, ins, o=o1, u="Bad Name")
    admin_id = (await conn.execute(text("select id from administrators where username = :u"), {"u": uname})).scalar_one()
    sess = ("insert into admin_sessions (organization_id, administrator_id, token_hash, expires_at) "
            "values (:o, :a, :h, now() + interval '8 hours')")
    await conn.execute(text(sess), dict(o=o1, a=admin_id, h=HASH))
    await rejected(conn, sess, o=o1, a=admin_id, h=HASH)
    await rejected(conn, sess, o=o2, a=admin_id, h="d" * 64)  # administrator belongs to another organization


async def test_audit_constraints(conn):
    o = await org(conn)
    ins = "insert into audit_events (organization_id, actor_type, event_type) values (:o, :a, :e)"
    await conn.execute(text(ins), dict(o=o, a="admin", e="agent.registered"))
    await conn.execute(text(ins), dict(o=None, a="anonymous", e="auth.login_failed"))  # the one org-less event
    await rejected(conn, ins, o=None, a="admin", e="agent.registered")
    await rejected(conn, ins, o=o, a="robot", e="agent.registered")
    await rejected(conn, ins, o=o, a="admin", e="Not A Valid Event")
