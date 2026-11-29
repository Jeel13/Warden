import json
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

pytestmark = pytest.mark.integration


@pytest.fixture
async def conn(engine, migrated_database):
    async with engine.connect() as c:
        yield c
        await c.rollback()


async def make_service(conn, org=None):
    org = org or uuid.uuid4()
    if not (await conn.execute(text("select 1 from organizations where id = :o"), {"o": org})).first():
        await conn.execute(text("insert into organizations (id, slug, name) values (:o, :s, 'O')"), {"o": org, "s": f"o-{org.hex[:8]}"})
    sid = uuid.uuid4()
    await conn.execute(text("insert into services (id, organization_id, name, slug, upstream_base_url, auth_config) "
                            "values (:i,:o,'S',:s,'http://x','{}')"), {"i": sid, "o": org, "s": f"s-{sid.hex[:8]}"})
    return org, sid


INS = ("insert into policies (organization_id, service_id, name, target, rules, version) "
       "values (:o, :s, :n, cast(:t as jsonb), cast(:r as jsonb), :v)")


async def rejected(conn, **p):
    with pytest.raises(IntegrityError):
        async with conn.begin_nested():
            await conn.execute(text(INS), p)


async def test_policy_constraints(conn):
    org, svc = await make_service(conn)
    other_org, other_svc = await make_service(conn)
    base = dict(o=org, s=svc, n="p", t=json.dumps({}), r=json.dumps([]), v=1)
    await conn.execute(text(INS), base)
    await rejected(conn, **base)                                   # duplicate name in organization and service
    await conn.execute(text(INS), {**base, "s": (await make_service(conn, org))[1]})  # same name, other service: fine
    await rejected(conn, **{**base, "n": "q", "v": 0})             # version must be at least 1
    await rejected(conn, **{**base, "n": ""})
    await rejected(conn, **{**base, "n": "x" * 101})
    await rejected(conn, **{**base, "n": "cross", "s": other_svc})  # service belongs to another organization
    await rejected(conn, **{**base, "n": "ghost", "o": other_org, "s": svc})


async def test_policy_creator_must_belong_to_the_organization(conn):
    org, svc = await make_service(conn)
    other_org, _ = await make_service(conn)
    admin = uuid.uuid4()
    await conn.execute(text("insert into administrators (id, organization_id, username, password_hash) values (:i, :o, :u, 'x')"),
                       {"i": admin, "o": other_org, "u": f"adm{admin.hex[:8]}"})
    with pytest.raises(IntegrityError):
        async with conn.begin_nested():
            await conn.execute(text("insert into policies (organization_id, service_id, name, target, rules, created_by) "
                                    "values (:o, :s, 'p', '{}', '[]', :c)"), {"o": org, "s": svc, "c": admin})
    # null creator (system seed) is allowed
    await conn.execute(text("insert into policies (organization_id, service_id, name, target, rules) "
                            "values (:o, :s, 'seeded', '{}', '[]')"), {"o": org, "s": svc})


async def test_audit_details_column_accepts_json_and_null(conn):
    org, _ = await make_service(conn)
    await conn.execute(text("insert into audit_events (organization_id, actor_type, event_type, details) "
                            "values (:o, 'system', 'policy.created', cast(:d as jsonb)), (:o, 'system', 'policy.updated', null)"),
                       {"o": org, "d": json.dumps({"rules": [{"id": "a"}]})})
