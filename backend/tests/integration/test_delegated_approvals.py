"""Delegated approvals against a real MerchantHub (isolated `merchanthub_e2e` database) with the recording transport.
A REVIEW reserves nothing; approval execution revalidates authority, entitlements and budgets and reserves atomically."""
import asyncio
from datetime import UTC, datetime, timedelta
import httpx
import pytest
from sqlalchemy import text
from tests.integration.delegation_support import create_task, customer_login
from tests.integration.gateway_support import bearer
from tests.integration.test_delegated_gateway import (  # noqa: F401  (fixtures)
    _slug, app, counters, env, hub_refunds, key, refund, reservations, transport,
)
pytestmark = pytest.mark.integration
A = "/api/v1/approvals"
async def pending(client, token, amount=7500, order=1042, headers=None):
    r = await refund(client, token, amount, order=order, headers=headers)
    assert r.status_code == 202, r.text
    assert r.json()["status"] == "pending"
    return r.json()
async def approve(tenant, approval_id):
    r = await tenant.post(f"{A}/{approval_id}/approve", {})
    return r.json()
async def two_op_task(client, d, **kw):
    r = await create_task(client, d["token"], **{"max_budget_operations": 2, **kw})
    assert r.status_code == 201, r.text
    return r.json()
# ------------------------------------------------------------------ the happy path
async def test_approval_executes_on_the_real_hub_with_one_consumed_reservation(env, transport, hub, engine):
    tenant, _, client, _, d = env
    task = (await create_task(client, d["token"])).json()
    a = await pending(client, task["token"])
    assert transport.business("POST") == [] and await reservations(engine, d["delegation_id"]) == []
    assert await counters(engine, d["delegation_id"], task["id"]) == (0, (0, 0))
    view = await approve(tenant, a["approval_id"])
    assert view["status"] == "executed" and view["upstream_status"] == 201 and view["execution_status"] == "confirmed_response", view
    assert await hub_refunds(hub) == (7500, 1)
    assert await reservations(engine, d["delegation_id"]) == [(7500, "consumed")]
    assert await counters(engine, d["delegation_id"], task["id"]) == (7500, (7500, 1))
    sent = transport.business("POST")[0][2]
    assert sent["x-warden-customer-id"] == "customer_001" and d["token"] not in sent["authorization"]
    again = await tenant.post(f"{A}/{a['approval_id']}/approve", {})
    assert again.status_code == 409 and await hub_refunds(hub) == (7500, 1)
    status = await client.get(a["status_url"], headers=bearer(task["token"]))
    assert status.status_code == 200 and status.json()["status"] == "executed"
    assert "decided_by" not in status.json() and "decision_note" not in status.json()
async def test_the_reservation_references_the_execution_request(env, engine):
    tenant, _, client, _, d = env
    task = (await create_task(client, d["token"])).json()
    a = await pending(client, task["token"])
    await approve(tenant, a["approval_id"])
    async with engine.connect() as c:
        row = (await c.execute(text("select r.api_request_id, ap.execution_request_id, ap.api_request_id from budget_reservations r "
                                    "join approvals ap on ap.execution_request_id = r.api_request_id where ap.id = cast(:i as uuid)"),
                               {"i": a["approval_id"]})).one()
    assert row[0] == row[1] and row[1] != row[2]  # the original REVIEW record is never rewritten
# ------------------------------------------------------------------ budgets at execution
async def test_two_pending_approvals_compete_for_one_task_operation(env, transport, hub, engine):
    tenant, _, client, _, d = env
    task = (await create_task(client, d["token"], limits={"budget_cents": 20000, "max_amount_cents": 10000})).json()  # one operation
    first = await pending(client, task["token"], 6000)
    second = await pending(client, task["token"], 7000)
    assert (await approve(tenant, first["approval_id"]))["status"] == "executed"
    lost = await approve(tenant, second["approval_id"])
    assert lost["status"] == "invalidated" and lost["status_reason"] == "task_operations_exhausted", lost
    assert await hub_refunds(hub) == (6000, 1) and await reservations(engine, d["delegation_id"]) == [(6000, "consumed")]
async def test_concurrent_approvals_of_competing_requests_never_overspend(env, transport, hub, engine):
    tenant, _, client, _, d = env
    task = (await create_task(client, d["token"])).json()
    ids = [(await pending(client, task["token"], 6000 + i))["approval_id"] for i in range(3)]
    results = await asyncio.gather(*(approve(tenant, i) for i in ids))
    assert sorted(r["status"] for r in results) == ["executed", "invalidated", "invalidated"], results
    assert (await hub_refunds(hub))[1] == 1 and len(await reservations(engine, d["delegation_id"])) == 1
async def test_direct_execution_and_approval_execution_share_the_budget(env, transport, hub, engine):
    tenant, _, client, _, d = env
    task = await two_op_task(client, d)  # 10000 cents, two operations
    a = await pending(client, task["token"], 7500)
    direct = await refund(client, task["token"], 5000)
    assert direct.status_code == 201
    view = await approve(tenant, a["approval_id"])
    assert view["status"] == "invalidated" and view["status_reason"] == "budget_exceeded", view
    assert await hub_refunds(hub) == (5000, 1)
    assert await counters(engine, d["delegation_id"], task["id"]) == (5000, (5000, 1))
async def test_budget_spent_elsewhere_in_the_delegation_invalidates(env, transport, hub, engine):
    tenant, _, client, _, d = env
    task = (await create_task(client, d["token"])).json()
    a = await pending(client, task["token"], 7500)
    async with engine.begin() as c:  # the delegation budget (20000) is nearly spent by other work
        await c.execute(text("update delegations set budget_used_cents = 15000 where id = cast(:i as uuid)"), {"i": d["delegation_id"]})
    view = await approve(tenant, a["approval_id"])
    assert view["status"] == "invalidated" and view["status_reason"] == "budget_exceeded", view
    assert transport.business("POST") == [] and await reservations(engine, d["delegation_id"]) == []
# ------------------------------------------------------------------ authority changes before approval
async def _revoke_delegation(env, hub):
    tenant, _, client, _, d = env
    _, owner = await customer_login(client._transport.app, None, "customer_001", hub.passwords["customer_001"],
                                    organization_slug=await _slug(tenant))
    r = await owner.client.post(f"/api/v1/customer/delegations/{d['delegation_id']}/revoke", headers=owner.headers())
    assert r.status_code == 200
async def _admin_revoke_delegation(env, hub):
    tenant, _, _, _, d = env
    assert (await tenant.post(f"/api/v1/delegations/{d['delegation_id']}/revoke")).status_code == 200
async def _revoke_task(env, hub, task, engine):
    assert (await env[0].post(f"/api/v1/task-grants/{task['id']}/revoke")).status_code == 200
async def _complete_task(env, hub, task, engine):
    r = await env[2].post(f"/api/v1/agent/task-grants/{task['id']}/complete", headers=bearer(task["token"]))
    assert r.status_code == 200, r.text
async def _expire_task(env, hub, task, engine):
    async with engine.begin() as c:
        await c.execute(text("update task_grants set created_at = :t - interval '1 hour', expires_at = :t where id = cast(:i as uuid)"),
                        {"t": datetime.now(UTC) - timedelta(seconds=1), "i": task["id"]})
async def _expire_delegation(env, hub, task, engine):
    async with engine.begin() as c:
        await c.execute(text("update delegations set created_at = :t - interval '1 hour', expires_at = :t where id = cast(:i as uuid)"),
                        {"t": datetime.now(UTC) - timedelta(seconds=1), "i": env[4]["delegation_id"]})
@pytest.mark.parametrize("change", ["customer_revokes", "admin_revokes", "task_revoked", "task_completed", "task_expired",
                                    "delegation_expired"])
async def test_authority_ended_before_approval_prevents_execution(env, transport, hub, engine, change):
    tenant, _, client, _, d = env
    task = (await create_task(client, d["token"])).json()
    a = await pending(client, task["token"])
    if change == "customer_revokes":
        await _revoke_delegation(env, hub)
    elif change == "admin_revokes":
        await _admin_revoke_delegation(env, hub)
    else:
        await {"task_revoked": _revoke_task, "task_completed": _complete_task, "task_expired": _expire_task,
               "delegation_expired": _expire_delegation}[change](env, hub, task, engine)
    view = await approve(tenant, a["approval_id"])
    assert view["status"] in ("invalidated", "expired") and view["execution_status"] in (None, "rejected"), view
    assert transport.business("POST") == [] and await hub_refunds(hub) == (0, 0)
    assert await reservations(engine, d["delegation_id"]) == []
async def test_entitlement_change_invalidates(env, transport, hub, engine):
    tenant, _, client, _, d = env
    task = (await create_task(client, d["token"])).json()
    a = await pending(client, task["token"])
    await hub.sql("update customers set refunds_enabled = false where id = 'customer_001'")
    view = await approve(tenant, a["approval_id"])
    assert view["status"] == "invalidated" and view["status_reason"] == "boundary_customer_entitlement", view
    assert transport.business("POST") == [] and await reservations(engine, d["delegation_id"]) == []
async def test_ownership_change_invalidates(env, transport, hub, engine):
    tenant, _, client, _, d = env
    task = (await create_task(client, d["token"])).json()
    a = await pending(client, task["token"])
    await hub.sql("update orders set customer_id = 'customer_002' where id = 1042")
    view = await approve(tenant, a["approval_id"])
    assert view["status"] == "invalidated", view
    assert transport.business("POST") == [] and await hub_refunds(hub) == (0, 0)
# ------------------------------------------------------------------ status access
async def test_status_is_visible_only_to_the_same_delegation(env, transport, hub):
    tenant, world, client, boot, d = env
    task = (await create_task(client, d["token"])).json()
    a = await pending(client, task["token"])
    assert (await client.get(a["status_url"], headers=bearer(d["token"]))).status_code == 200  # same delegation
    for token in (boot, world.tokens["ops"], world.tokens["scout"]):
        assert (await client.get(a["status_url"], headers=bearer(token))).status_code == 404
# ------------------------------------------------------------------ outcomes
async def test_an_unknown_outcome_retains_the_reservation(env, transport, hub, engine):
    tenant, _, client, _, d = env
    task = (await create_task(client, d["token"])).json()
    a = await pending(client, task["token"])
    transport.faults["/orders/1042/refund"] = ("after", httpx.ReadTimeout("slow"))
    view = await approve(tenant, a["approval_id"])
    assert view["status"] == "unknown" and view["execution_status"] == "unknown", view
    assert await hub_refunds(hub) == (7500, 1)
    assert await reservations(engine, d["delegation_id"]) == [(7500, "unknown")]
    again = await tenant.post(f"{A}/{a['approval_id']}/approve", {})
    assert again.status_code == 409 and len(transport.business("POST")) == 1  # never reclaimed
async def test_a_confirmed_409_releases_the_reservation_and_fails_the_approval(env, transport, hub, engine):
    tenant, _, client, _, d = env
    task = (await create_task(client, d["token"])).json()
    a = await pending(client, task["token"])
    await hub.sql("update orders set total_cents = 5000 where id = 1042")  # MerchantHub now refuses 7500
    view = await approve(tenant, a["approval_id"])
    assert view["status"] == "failed" and view["upstream_status"] == 409, view
    assert await hub_refunds(hub) == (0, 0)
    assert await reservations(engine, d["delegation_id"]) == [(7500, "released")]
    assert await counters(engine, d["delegation_id"], task["id"]) == (0, (0, 0))
async def test_a_rejected_delegated_approval_reserves_and_executes_nothing(env, transport, hub, engine):
    tenant, _, client, _, d = env
    task = (await create_task(client, d["token"])).json()
    a = await pending(client, task["token"])
    r = await tenant.post(f"{A}/{a['approval_id']}/reject", {"note": "not eligible"})
    assert r.status_code == 200 and r.json()["status"] == "rejected"
    assert (await tenant.post(f"{A}/{a['approval_id']}/approve", {})).status_code == 409
    assert transport.business("POST") == [] and await reservations(engine, d["delegation_id"]) == []
    status = await client.get(a["status_url"], headers=bearer(task["token"]))
    assert status.json()["status"] == "rejected" and "decision_note" not in status.json()
async def test_repeating_the_original_request_after_execution_does_not_repeat_it(env, transport, hub, engine):
    tenant, _, client, _, d = env
    task = await two_op_task(client, d)
    headers = key()
    a = await pending(client, task["token"], headers=headers)
    assert (await approve(tenant, a["approval_id"]))["status"] == "executed"
    again = await refund(client, task["token"], 7500, headers=headers)
    assert again.status_code in (202, 409), again.text
    assert await hub_refunds(hub) == (7500, 1) and len(await reservations(engine, d["delegation_id"])) == 1
# ------------------------------------------------------------------ Specification 08: the trace of delegated requests
async def _stages(engine, request_id):
    from app.gateway.trace import explain
    async with engine.connect() as c:
        trace = (await c.execute(text("select trace from api_requests where id = cast(:i as uuid)"), {"i": request_id})).scalar_one()
    return {s["stage"]: s["status"] for s in explain(trace)["stages"]}
async def test_a_delegated_refund_records_every_stage(env, transport, hub, engine):
    _, _, client, _, d = env
    task = (await create_task(client, d["token"])).json()
    r = await refund(client, task["token"], 2500)
    assert r.status_code == 201
    s = await _stages(engine, r.headers["x-request-id"])
    assert all(s[k] == "passed" for k in ("authentication", "organization", "resolution", "validation", "delegation", "entitlement",
                                           "resource", "task", "policy", "budget", "dispatch")), s
    assert s["approval"] == "not_applicable"
async def test_a_delegated_budget_denial_fails_the_budget_stage(env, transport, hub, engine):
    _, _, client, _, d = env
    task = (await create_task(client, d["token"], limits={"budget_cents": 3000, "max_amount_cents": 3000})).json()
    r = await refund(client, task["token"], 4000)
    assert r.status_code == 403
    s = await _stages(engine, r.headers["x-request-id"])
    assert s["budget"] == "failed" and s["dispatch"] == "not_reached" and s["entitlement"] == "passed"
async def test_a_delegated_entitlement_denial_fails_the_entitlement_stage(env, transport, hub, engine):
    _, _, client, _, d = env
    task = (await create_task(client, d["token"])).json()
    await hub.sql("update customers set refunds_enabled = false where id = 'customer_001'")
    r = await refund(client, task["token"], 100)
    s = await _stages(engine, r.headers["x-request-id"])
    assert s["entitlement"] == "failed" and s["resource"] == "not_reached" and s["dispatch"] == "not_reached"
# ------------------------------------------------------------------ Specification 08: budget breakdowns
async def test_budget_breakdown_separates_consumed_reserved_and_unknown(env, transport, hub, engine):
    tenant, _, client, _, d = env
    task = (await create_task(client, d["token"], max_budget_operations=2)).json()
    assert (await refund(client, task["token"], 2500)).status_code == 201
    transport.faults["/orders/1042/refund"] = ("after", httpx.ReadTimeout("slow"))
    assert (await refund(client, task["token"], 1500)).status_code == 504
    b = (await tenant.client.get(f"/api/v1/delegations/{d['delegation_id']}/budget")).json()
    assert (b["consumed_cents"], b["unknown_cents"], b["reserved_cents"], b["used_cents"]) == (2500, 1500, 0, 4000)
    assert b["available_cents"] == 20000 - 4000  # the unknown amount is never available again
    t = (await tenant.client.get(f"/api/v1/task-grants/{task['id']}/budget")).json()
    assert t["operations"] == {"max": 2, "used": 2, "remaining": 0} and t["available_cents"] == 10000 - 4000
    assert {r["status"] for r in t["reservations"]} == {"consumed", "unknown"}
async def test_budget_breakdowns_are_organization_scoped(env, make_tenant):
    _, _, client, _, d = env
    task = (await create_task(client, d["token"])).json()
    other = await make_tenant()
    assert (await other.client.get(f"/api/v1/delegations/{d['delegation_id']}/budget")).status_code == 404
    assert (await other.client.get(f"/api/v1/task-grants/{task['id']}/budget")).status_code == 404
async def test_endpoint_list_shows_read_only_execution_controls(env):
    tenant, world, *_ = env
    endpoints = (await tenant.client.get(f"/api/v1/services/{world.service_id}/endpoints")).json()
    by_op = {e["operation_id"]: e for e in endpoints}
    assert by_op["orders.refund"]["execution_control"] == {"requires_task": True, "budget_field": "amount_cents",
                                                          "no_effect_statuses": by_op["orders.refund"]["execution_control"]["no_effect_statuses"]}
    assert 409 in by_op["orders.refund"]["execution_control"]["no_effect_statuses"]
    assert by_op["products.read"]["execution_control"] is None
