"""Delegated and task-scoped gateway requests against a real MerchantHub (isolated database), with a
recording transport that can also inject failures. Real refunds are executed on `merchanthub_e2e` only."""

import asyncio
import uuid
from dataclasses import dataclass, field

import httpx
import pytest
from sqlalchemy import text

from app.audit.service import audit
from app.gateway import recorder as recorder_module
from app.main import create_app
from tests.integration.delegation_support import bootstrap_token, create_task, new_client, obtain_delegated_token, world_with_controls
from tests.integration.gateway_support import bearer

pytestmark = pytest.mark.integration
G = "/gateway/merchanthub"


@dataclass
class Recorder(httpx.AsyncBaseTransport):
    """Forwards to the real MerchantHub and records every call. `faults` maps a path to an injected failure:
    an exception raised before sending, or ("after", exc) raised after the real call completed."""

    inner: httpx.AsyncHTTPTransport = field(default_factory=httpx.AsyncHTTPTransport)
    calls: list[tuple[str, str, dict]] = field(default_factory=list)
    faults: dict = field(default_factory=dict)

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        path = request.url.raw_path.decode()
        self.calls.append((request.method, path, dict(request.headers)))
        fault = self.faults.get(path)
        if isinstance(fault, Exception):
            raise fault
        response = await self.inner.handle_async_request(request)
        if isinstance(fault, tuple) and fault[0] == "after":
            await response.aread()
            raise fault[1]
        return response

    def business(self, method=None):
        return [c for c in self.calls if not c[1].startswith("/internal/") and (method is None or c[0] == method)]


@pytest.fixture
def transport():
    return Recorder()


@pytest.fixture
async def app(hub_settings, engine, migrated_database, hub, transport):
    return create_app(hub_settings, engine, upstream_transport=transport)


@pytest.fixture
async def env(app, make_tenant, hub_settings, engine, hub, transport):
    await hub.sql("update orders set total_cents = 100000 where id = 1042")  # enough balance for the budget scenarios
    tenant = await make_tenant()
    world = await world_with_controls(tenant, hub_settings, engine)
    client = new_client(app)
    boot = await bootstrap_token(tenant, world.agents["assistant"]["id"])
    delegation = await obtain_delegated_token(app, client, boot, hub)
    transport.calls.clear()  # only record what the scenario itself causes
    return tenant, world, client, boot, delegation


def key():
    return {"Idempotency-Key": "k-" + uuid.uuid4().hex}


async def refund(client, token, amount, order=1042, headers=None):
    return await client.post(f"{G}/orders/{order}/refund", json={"amount_cents": amount, "currency": "USD"},
                             headers={**bearer(token), **(headers or key())})


async def hub_refunds(hub, order=1042):
    rows = await hub.sql("select coalesce(sum(amount_cents), 0), count(*) from refunds where order_id = :o", o=order)
    return tuple(rows[0])


async def counters(engine, delegation_id, task_id=None):
    async with engine.connect() as c:
        d = (await c.execute(text("select budget_used_cents from delegations where id = cast(:i as uuid)"), {"i": delegation_id})).scalar_one()
        t = None
        if task_id:
            t = tuple((await c.execute(text("select budget_used_cents, budget_operations_used from task_grants where id = cast(:i as uuid)"),
                                       {"i": task_id})).one())
    return d, t


async def reservations(engine, delegation_id):
    async with engine.connect() as c:
        return [tuple(r) for r in await c.execute(text("select amount_cents, status from budget_reservations where delegation_id = cast(:i as uuid) "
                                                       "order by created_at"), {"i": delegation_id})]


def reason(r):
    return r.json()["error"].get("reason_code") or r.json()["error"]["code"]


# ------------------------------------------------------------------ credential purposes on the gateway
async def test_bootstrap_credentials_never_reach_business_operations(env, transport):
    _, _, client, boot, _ = env
    for method, path in (("GET", "/products"), ("GET", "/orders/1042")):
        r = await client.request(method, G + path, headers=bearer(boot))
        assert r.status_code == 403 and reason(r) == "delegation_required"
    r = await refund(client, boot, 100)
    assert r.status_code == 403 and reason(r) == "delegation_required"
    assert transport.calls == []  # not even an entitlement or context call


async def test_a_delegated_credential_reads_owned_orders_only(env, transport):
    _, _, client, _, d = env
    own = await client.get(f"{G}/orders/1042", headers=bearer(d["token"]))
    assert own.status_code == 200 and own.json()["customer_id"] == "customer_001"
    other = await client.get(f"{G}/orders/2045", headers=bearer(d["token"]))
    missing = await client.get(f"{G}/orders/999999", headers=bearer(d["token"]))
    assert other.status_code == missing.status_code == 403
    assert reason(other) == reason(missing) == "no_matching_allow"  # not an existence or ownership oracle
    assert [p for m, p, _ in transport.business()] == ["/orders/1042"]
    sent = transport.business()[0][2]
    assert sent["x-warden-customer-id"] == "customer_001"  # the verified subject, nothing the agent supplied
    assert sent["authorization"].startswith("Bearer ") and d["token"] not in sent["authorization"]


async def test_inventory_and_revenue_stay_denied(env, transport):
    _, _, client, _, d = env
    for path in ("/inventory", "/reports/revenue"):
        r = await client.get(G + path, headers=bearer(d["token"]))
        assert r.status_code == 403
    assert transport.business() == []


async def test_spoofed_identity_headers_change_nothing(env, transport):
    _, _, client, _, d = env
    r = await client.get(f"{G}/orders/2045", headers={**bearer(d["token"]), "X-Warden-Customer-Id": "customer_002"})
    assert r.status_code == 403
    await client.get(f"{G}/orders/1042", headers={**bearer(d["token"]), "X-Warden-Customer-Id": "customer_002"})
    assert all(h.get("x-warden-customer-id") == "customer_001" for _, _, h in transport.business())


async def test_refunds_require_a_task_even_for_a_broader_delegated_credential(env, transport, engine):
    _, _, client, _, d = env
    r = await refund(client, d["token"], 2500)
    assert r.status_code == 403 and reason(r) == "task_required"
    assert transport.business() == [] and await reservations(engine, d["delegation_id"]) == []


async def test_idempotency_keys_are_required_for_budget_consuming_operations(env, transport):
    _, _, client, _, d = env
    task = (await create_task(client, d["token"])).json()
    r = await client.post(f"{G}/orders/1042/refund", json={"amount_cents": 100, "currency": "USD"}, headers=bearer(task["token"]))
    assert r.status_code == 422 and r.json()["error"]["code"] == "idempotency_key_required"
    assert transport.business() == []


# ------------------------------------------------------------------ task-scoped refunds
async def test_a_task_refund_executes_and_consumes_its_reservation(env, transport, hub, engine):
    _, _, client, _, d = env
    task = (await create_task(client, d["token"])).json()
    r = await refund(client, task["token"], 2500)
    assert r.status_code == 201 and r.json()["simulated"] is True
    assert await hub_refunds(hub) == (2500, 1)
    assert await counters(engine, d["delegation_id"], task["id"]) == (2500, (2500, 1))
    assert await reservations(engine, d["delegation_id"]) == [(2500, "consumed")]
    sent = transport.business("POST")[0][2]
    assert sent["x-warden-customer-id"] == "customer_001" and sent["idempotency-key"].startswith("wk-")
    second = await refund(client, task["token"], 1000)
    assert second.status_code == 403 and reason(second) == "task_operations_exhausted"
    assert await hub_refunds(hub) == (2500, 1)
    assert (await client.get(f"{G}/orders/1042", headers=bearer(task["token"]))).status_code == 200  # reads still fine


async def test_review_checks_eligibility_but_never_reserves_or_dispatches(env, transport, hub, engine):
    _, _, client, _, d = env
    task = (await create_task(client, d["token"])).json()
    r = await refund(client, task["token"], 7500)
    assert r.status_code == 202 and r.json()["status"] == "pending"  # Specification 07: a pending approval
    assert transport.business("POST") == [] and await reservations(engine, d["delegation_id"]) == []
    assert await counters(engine, d["delegation_id"], task["id"]) == (0, (0, 0))
    over = await refund(client, task["token"], 12000)  # above the task's limit: denied, not sent for review
    assert over.status_code == 403 and reason(over) == "amount_limit_exceeded"


async def test_resources_and_operations_outside_the_task_are_denied(env, transport):
    _, _, client, _, d = env
    task = (await create_task(client, d["token"])).json()
    for r in (await client.get(f"{G}/orders/1043", headers=bearer(task["token"])),
              await refund(client, task["token"], 100, order=1043),
              await client.get(f"{G}/products", headers=bearer(task["token"]))):
        assert r.status_code == 403 and reason(r) == "task_scope"
    assert transport.business() == []


async def test_new_tasks_never_replenish_the_delegation_budget(env, transport, hub, engine):
    _, _, client, _, d = env
    four = {"max_budget_operations": 4}
    tasks = [(await create_task(client, d["token"], **four)).json() for _ in range(3)]  # 3 x 10000 against a 20000 delegation
    results = []
    for t in tasks:
        for _ in range(2):
            results.append(await refund(client, t["token"], 5000))
    assert [r.status_code for r in results[:4]] == [201] * 4
    assert all(r.status_code == 403 and reason(r) == "budget_exceeded" for r in results[4:])
    assert await hub_refunds(hub) == (20000, 4)
    assert (await counters(engine, d["delegation_id"]))[0] == 20000
    late = await create_task(client, d["token"], limits={"budget_cents": 1, "max_amount_cents": 1})
    assert late.status_code == 422 and late.json()["error"]["code"] == "scope_exceeded"


# ------------------------------------------------------------------ idempotency and concurrency
async def test_duplicate_keys_never_execute_twice_and_conflicting_reuse_is_rejected(env, transport, hub):
    _, _, client, _, d = env
    task = (await create_task(client, d["token"], max_budget_operations=3)).json()
    k = key()
    first = await refund(client, task["token"], 2500, headers=k)
    again = await refund(client, task["token"], 2500, headers=k)
    changed = await refund(client, task["token"], 2600, headers=k)
    assert (first.status_code, again.status_code, changed.status_code) == (201, 409, 409)
    assert again.json()["error"]["code"] == "duplicate_request" and changed.json()["error"]["code"] == "idempotency_key_conflict"
    assert await hub_refunds(hub) == (2500, 1) and len(transport.business("POST")) == 1


async def test_concurrent_requests_for_one_remaining_operation_admit_exactly_one(env, transport, hub, engine):
    _, _, client, _, d = env
    task = (await create_task(client, d["token"])).json()  # one budget operation
    results = await asyncio.gather(*[refund(client, task["token"], 1000) for _ in range(6)])
    codes = sorted(r.status_code for r in results)
    assert codes == [201] + [403] * 5
    assert {reason(r) for r in results if r.status_code == 403} == {"task_operations_exhausted"}
    assert await hub_refunds(hub) == (1000, 1)
    assert await counters(engine, d["delegation_id"], task["id"]) == (1000, (1000, 1))


async def test_concurrent_duplicates_create_one_reservation_and_one_execution(env, transport, hub, engine):
    _, _, client, _, d = env
    task = (await create_task(client, d["token"], max_budget_operations=5)).json()
    k = key()
    results = await asyncio.gather(*[refund(client, task["token"], 1500, headers=k) for _ in range(6)])
    assert sorted(r.status_code for r in results) == [201] + [409] * 5
    assert await hub_refunds(hub) == (1500, 1) and len(transport.business("POST")) == 1
    assert await reservations(engine, d["delegation_id"]) == [(1500, "consumed")]


# ------------------------------------------------------------------ failures and settlement
async def test_audit_failure_rolls_back_the_whole_reservation(env, transport, hub, engine, monkeypatch):
    _, _, client, _, d = env
    task = (await create_task(client, d["token"])).json()
    original = audit.record

    async def broken(session, ctx, **kw):
        if kw.get("event_type") == "budget.reserved":
            raise RuntimeError("audit down")
        return await original(session, ctx, **kw)

    monkeypatch.setattr(audit, "record", broken)
    r = await refund(client, task["token"], 2500)
    assert r.status_code == 503 and transport.business("POST") == []
    monkeypatch.undo()
    assert await counters(engine, d["delegation_id"], task["id"]) == (0, (0, 0))
    assert await reservations(engine, d["delegation_id"]) == [] and await hub_refunds(hub) == (0, 0)


async def test_a_confirmed_no_effect_response_releases_the_reservation(env, transport, hub, engine):
    _, _, client, _, d = env
    task = (await create_task(client, d["token"], resource_constraints={"order": ["1043"]})).json()  # 1043 has 4500 refundable
    r = await refund(client, task["token"], 5000, order=1043)
    assert r.status_code == 409 and r.json()["error"]["code"] == "refund_exceeds_balance"  # MerchantHub's own invariant
    assert await reservations(engine, d["delegation_id"]) == [(5000, "released")]
    assert await counters(engine, d["delegation_id"], task["id"]) == (0, (0, 0))  # budget and operation returned
    ok = await refund(client, task["token"], 4500, order=1043)
    assert ok.status_code == 201


async def test_a_connection_failure_before_sending_releases(env, transport, engine):
    _, _, client, _, d = env
    task = (await create_task(client, d["token"])).json()
    transport.faults["/orders/1042/refund"] = httpx.ConnectError("refused")
    r = await refund(client, task["token"], 2500)
    assert r.status_code == 502 and r.json()["error"]["execution_status"] == "failed_pre_dispatch"
    assert await reservations(engine, d["delegation_id"]) == [(2500, "released")]
    assert await counters(engine, d["delegation_id"], task["id"]) == (0, (0, 0))


async def test_a_timeout_after_execution_is_unknown_and_retains_the_reservation(env, transport, hub, engine):
    _, _, client, _, d = env
    task = (await create_task(client, d["token"], max_budget_operations=2)).json()
    transport.faults["/orders/1042/refund"] = ("after", httpx.ReadTimeout("slow"))
    r = await refund(client, task["token"], 2500)
    assert r.status_code == 504 and r.json()["error"]["execution_status"] == "unknown"
    assert await hub_refunds(hub) == (2500, 1)  # it did execute
    assert await reservations(engine, d["delegation_id"]) == [(2500, "unknown")]
    assert await counters(engine, d["delegation_id"], task["id"]) == (2500, (2500, 1))  # never released
    async with engine.connect() as c:
        status = (await c.execute(text("select execution_status from api_requests where id = cast(:i as uuid)"),
                                  {"i": r.headers["x-request-id"]})).scalar_one()
    assert status == "unknown"


async def test_an_ambiguous_upstream_error_retains_the_reservation(env, transport, engine, hub):
    _, _, client, _, d = env
    task = (await create_task(client, d["token"])).json()
    await hub.sql("create or replace function t_block() returns trigger language plpgsql as $$ begin raise exception 'blocked'; end $$")
    await hub.sql("create trigger t_block before insert on refunds for each row execute function t_block()")  # MerchantHub answers 500
    try:
        r = await refund(client, task["token"], 2500)
    finally:
        await hub.sql("drop trigger t_block on refunds")
        await hub.sql("drop function t_block()")
    assert r.status_code == 500
    assert await reservations(engine, d["delegation_id"]) == [(2500, "unknown")]


async def test_outcome_persistence_failure_keeps_the_reservation_reserved(env, transport, hub, engine, monkeypatch):
    _, _, client, _, d = env
    task = (await create_task(client, d["token"])).json()

    async def broken(self, *a, **k):
        raise recorder_module.PersistenceFailure("outcome")

    monkeypatch.setattr(recorder_module.RequestRecorder, "outcome", broken)
    r = await refund(client, task["token"], 2500)
    assert r.status_code == 500 and r.json()["error"]["code"] == "outcome_unrecorded"
    assert await hub_refunds(hub) == (2500, 1)
    assert await reservations(engine, d["delegation_id"]) == [(2500, "reserved")]


# ------------------------------------------------------------------ entitlements and revocation
async def test_current_entitlements_are_rechecked_on_every_request(env, transport, hub):
    _, _, client, _, d = env
    task = (await create_task(client, d["token"], max_budget_operations=2)).json()
    await hub.sql("update customers set refunds_enabled = false where id = 'customer_001'")
    r = await refund(client, task["token"], 100)
    assert r.status_code == 403 and reason(r) == "boundary_customer_entitlement"
    assert transport.business("POST") == []
    await hub.sql("update customers set status = 'suspended' where id = 'customer_001'")
    assert (await client.get(f"{G}/orders/1042", headers=bearer(d["token"]))).status_code == 403
    await hub.sql("update customers set status = 'active', refunds_enabled = true where id = 'customer_001'")
    assert (await refund(client, task["token"], 100)).status_code == 201


async def test_unavailable_entitlements_fail_closed(env, transport):
    _, _, client, _, d = env
    transport.faults["/internal/context/customers/customer_001/entitlements"] = httpx.ConnectError("down")
    r = await client.get(f"{G}/orders/1042", headers=bearer(d["token"]))
    assert r.status_code == 503 and reason(r) == "entitlement_unavailable"
    assert transport.business() == []


async def test_revocation_applies_to_the_next_request(env, transport, hub):
    tenant, _, client, _, d = env
    task = (await create_task(client, d["token"], max_budget_operations=3)).json()
    assert (await refund(client, task["token"], 100)).status_code == 201
    await tenant.post(f"/api/v1/task-grants/{task['id']}/revoke")
    assert (await refund(client, task["token"], 100)).status_code == 401
    assert (await client.get(f"{G}/orders/1042", headers=bearer(d["token"]))).status_code == 200
    _, owner = await __import__("tests.integration.delegation_support", fromlist=["x"]).customer_login(
        client._transport.app, None, "customer_001", hub.passwords["customer_001"], organization_slug=await _slug(tenant))
    assert (await owner.client.post(f"/api/v1/customer/delegations/{d['delegation_id']}/revoke", headers=owner.headers())).status_code == 200
    assert (await client.get(f"{G}/orders/1042", headers=bearer(d["token"]))).status_code == 401
    assert len(transport.business("POST")) == 1


async def _slug(tenant):
    r = await tenant.client.get("/api/v1/auth/me")
    return r.json()["organization"]["slug"]


async def test_independent_agents_are_unaffected(env, transport):
    _, world, client, _, _ = env
    r = await client.get(f"{G}/products", headers=bearer(world.tokens["scout"]))
    assert r.status_code == 200
    r = await client.post(f"{G}/orders/1042/refund", json={"amount_cents": 100, "currency": "USD"}, headers=bearer(world.tokens["ops"]))
    assert r.status_code == 201  # independent refunds need no task, budget or idempotency key
    assert all("x-warden-customer-id" not in h for m, p, h in transport.business() if p in ("/products", "/orders/1042/refund"))
