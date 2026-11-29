"""Task grants: narrowing, credentials, completion and revocation. Real MerchantHub for consent."""

from datetime import datetime

import pytest
from sqlalchemy import text

from app.core.database import create_session_factory
from app.identity.authenticator import AgentAuthenticationError, authenticate_agent
from app.main import create_app
from tests.integration.delegation_support import bootstrap_token, create_task, new_client, obtain_delegated_token, world_with_controls
from tests.integration.gateway_support import bearer

pytestmark = pytest.mark.integration
T = "/api/v1/agent/task-grants"


@pytest.fixture
async def app(hub_settings, engine, migrated_database, hub):
    return create_app(hub_settings, engine)


@pytest.fixture
async def env(app, make_tenant, hub_settings, engine, hub):
    tenant = await make_tenant()
    world = await world_with_controls(tenant, hub_settings, engine)
    client = new_client(app)
    boot = await bootstrap_token(tenant, world.agents["assistant"]["id"])
    delegation = await obtain_delegated_token(app, client, boot, hub)
    return tenant, world, client, boot, delegation


async def auth_reason(engine, token):
    async with create_session_factory(engine)() as s:
        try:
            await authenticate_agent(s, f"Bearer {token}")
            return None
        except AgentAuthenticationError as exc:
            return exc.reason


async def test_a_narrow_task_is_created_with_a_bounded_task_credential(env, engine):
    _, _, client, _, d = env
    r = await create_task(client, d["token"])
    assert r.status_code == 201, r.text
    task = r.json()
    assert task["token"].startswith("wda_") and task["status"] == "active" and task["max_budget_operations"] == 1
    assert task["resource_constraints"] == {"order": ["1042"]} and task["budget_cents"] == 10000
    age = (datetime.fromisoformat(task["expires_at"]) - datetime.fromisoformat(task["created_at"])).total_seconds()
    assert 899 <= age <= 901  # default 15 minutes
    async with create_session_factory(engine)() as s:
        p = await authenticate_agent(s, f"Bearer {task['token']}")
    assert (p.purpose, str(p.task_grant_id), str(p.delegation_id)) == ("task", task["id"], d["delegation_id"])
    async with engine.connect() as c:
        cred_expiry = (await c.execute(text("select expires_at from credentials where task_grant_id = :t"), {"t": p.task_grant_id})).scalar_one()
    assert cred_expiry.isoformat() <= task["expires_at"].replace("Z", "+00:00")


@pytest.mark.parametrize(
    "body,code",
    [
        ({"operations": ["orders.read", "orders.delete"]}, "scope_exceeded"),        # delete is above the agent's ceiling
        ({"operations": ["orders.read", "customers.read"], "limits": None, "max_budget_operations": 0}, "scope_exceeded"),
        ({"limits": {"budget_cents": 20001, "max_amount_cents": 10000}}, "scope_exceeded"),
        ({"limits": {"budget_cents": 10000, "max_amount_cents": 20001}}, "scope_exceeded"),
        ({"max_budget_operations": 0}, "invalid_scope"),
        ({"limits": None}, "invalid_scope"),
        ({"ttl_seconds": 3601}, "invalid_scope"), ({"ttl_seconds": 59}, "invalid_scope"),
        ({"resource_constraints": {"order": ["../1042"]}}, "invalid_scope"),
    ],
)
async def test_tasks_never_expand_the_delegation(env, body, code):
    _, _, client, _, d = env
    payload = {k: v for k, v in body.items()}
    r = await create_task(client, d["token"], **payload) if all(v is not None for v in payload.values()) else await _task_without(client, d["token"], payload)
    assert r.status_code in (409, 422) and r.json()["error"]["code"] == code, r.text


async def _task_without(client, token, payload):
    base = {"operations": ["orders.read", "orders.tracking", "orders.refund"], "resource_constraints": {"order": ["1042"]},
            "limits": {"budget_cents": 10000, "max_amount_cents": 10000}, "max_budget_operations": 1}
    base.update(payload)
    return await client.post(T, json={k: v for k, v in base.items() if v is not None}, headers=bearer(token))


async def test_a_constrained_delegation_cannot_be_widened_by_a_task(app, make_tenant, hub_settings, engine, hub):
    tenant = await make_tenant()
    world = await world_with_controls(tenant, hub_settings, engine)
    client = new_client(app)
    boot = await bootstrap_token(tenant, world.agents["assistant"]["id"])
    d = await obtain_delegated_token(app, client, boot, hub, resource_constraints={"order": ["1042", "1043"]})
    assert (await create_task(client, d["token"], resource_constraints={"order": ["1042", "2045"]})).status_code == 422
    assert (await create_task(client, d["token"], resource_constraints={})).status_code == 422
    assert (await create_task(client, d["token"], resource_constraints={"order": ["1043"]})).status_code == 201


async def test_only_delegated_credentials_create_tasks(env):
    _, world, client, boot, d = env
    task = (await create_task(client, d["token"])).json()
    for token in (boot, world.tokens["scout"], task["token"]):
        assert (await create_task(client, token)).status_code == 401


async def test_task_lifetime_never_exceeds_the_delegation(app, make_tenant, hub_settings, engine, hub):
    tenant = await make_tenant()
    world = await world_with_controls(tenant, hub_settings, engine)
    client = new_client(app)
    boot = await bootstrap_token(tenant, world.agents["assistant"]["id"])
    d = await obtain_delegated_token(app, client, boot, hub, ttl_seconds=120)
    task = (await create_task(client, d["token"], ttl_seconds=3600)).json()
    assert task["expires_at"] <= d["expires_at"].replace("+00:00", "Z") or task["expires_at"][:19] <= d["expires_at"][:19]


async def test_tasks_cannot_take_more_than_the_remaining_delegation_budget(env, engine):
    _, _, client, _, d = env
    async with engine.begin() as c:  # as if 15000 of the 20000 had been reserved by earlier tasks
        await c.execute(text("update delegations set budget_used_cents = 15000 where id = cast(:i as uuid)"), {"i": d["delegation_id"]})
    r = await create_task(client, d["token"], limits={"budget_cents": 10000, "max_amount_cents": 10000})
    assert r.status_code == 422 and r.json()["error"]["code"] == "scope_exceeded"
    assert (await create_task(client, d["token"], limits={"budget_cents": 5000, "max_amount_cents": 5000})).status_code == 201


async def test_completion_by_the_task_or_its_delegation_and_its_effects(env, engine):
    _, world, client, _, d = env
    t1 = (await create_task(client, d["token"])).json()
    t2 = (await create_task(client, d["token"])).json()
    assert (await client.get(f"{T}/{t1['id']}", headers=bearer(t2["token"]))).status_code == 404  # a task sees only itself
    r = await client.post(f"{T}/{t1['id']}/complete", headers=bearer(t1["token"]))
    assert r.status_code == 200 and r.json()["status"] == "completed"
    assert await auth_reason(engine, t1["token"]) in ("revoked", "parent_inactive")
    assert (await client.post(f"{T}/{t1['id']}/complete", headers=bearer(d["token"]))).status_code == 409
    assert (await client.post(f"{T}/{t2['id']}/complete", headers=bearer(d["token"]))).status_code == 200
    assert await auth_reason(engine, d["token"]) is None  # the delegated credential stays valid


async def test_other_agents_never_see_or_complete_a_task(app, env, hub, hub_settings, engine, make_tenant):
    tenant, world, client, _, d = env
    task = (await create_task(client, d["token"])).json()
    other_tenant = await make_tenant()
    other_world = await world_with_controls(other_tenant, hub_settings, engine)
    other_boot = await bootstrap_token(other_tenant, other_world.agents["assistant"]["id"])
    other = await obtain_delegated_token(app, client, other_boot, hub)
    assert (await client.get(f"{T}/{task['id']}", headers=bearer(other["token"]))).status_code == 404
    assert (await client.post(f"{T}/{task['id']}/complete", headers=bearer(other["token"]))).status_code == 404
    assert (await other_tenant.client.get(f"/api/v1/task-grants/{task['id']}")).status_code == 404
    assert (await other_tenant.post(f"/api/v1/task-grants/{task['id']}/revoke")).status_code == 404


async def test_administrators_list_and_revoke_tasks(env, engine):
    tenant, _, client, _, d = env
    task = (await create_task(client, d["token"])).json()
    assert [t["id"] for t in (await tenant.client.get("/api/v1/task-grants")).json()] == [task["id"]]
    r = await tenant.post(f"/api/v1/task-grants/{task['id']}/revoke")
    assert r.status_code == 200 and r.json()["status"] == "revoked"
    assert await auth_reason(engine, task["token"]) in ("revoked", "parent_inactive")


async def test_revoking_the_delegation_revokes_its_tasks_and_credentials(env, engine):
    tenant, _, client, _, d = env
    tasks = [(await create_task(client, d["token"])).json() for _ in range(2)]
    r = await tenant.post(f"/api/v1/delegations/{d['delegation_id']}/revoke")
    assert r.status_code == 200
    for token in [d["token"]] + [t["token"] for t in tasks]:
        assert await auth_reason(engine, token) in ("revoked", "parent_inactive")
    statuses = [t["status"] for t in (await tenant.client.get("/api/v1/task-grants")).json()]
    assert statuses == ["revoked", "revoked"]
    assert (await create_task(client, d["token"])).status_code == 401


async def test_task_events_are_audited(env, engine):
    tenant, _, client, _, d = env
    task = (await create_task(client, d["token"])).json()
    await client.post(f"{T}/{task['id']}/complete", headers=bearer(task["token"]))
    async with engine.connect() as c:
        rows = (await c.execute(text("select event_type, actor_type, metadata::text from audit_events where organization_id = :o "
                                     "and event_type like 'task.%' order by created_at"), {"o": tenant.org_id})).all()
        dump = repr((await c.execute(text("select * from audit_events"))).all())
    assert [r[0] for r in rows] == ["task.created", "task.completed"] and all(r[1] == "agent" for r in rows)
    assert task["token"] not in dump
