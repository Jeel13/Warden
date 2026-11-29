"""Approvals for an independent agent (ops bot: refunds above 5000 cents need review), with the instrumented upstream."""

import asyncio
import json
import uuid

import httpx
import pytest
from sqlalchemy import text

from app.audit.service import audit
from app.gateway import recorder as recorder_module
from tests.integration.conftest import ORIGIN
from tests.integration.gateway_support import json_response
from httpx import ASGITransport, AsyncClient
from app.main import create_app
from tests.integration.test_gateway import GW, G, call, double, gworld  # noqa: F401  (fixtures)

pytestmark = pytest.mark.integration
A = "/api/v1/approvals"
BIG = {"amount_cents": 7500, "currency": "USD"}


@pytest.fixture
async def app(settings, engine, migrated_database, double):
    """One application for administrators and agents, so approval execution reaches the double."""
    return create_app(settings, engine, upstream_transport=double.transport())


@pytest.fixture
async def gw(app, double):
    async with AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://localhost") as c:
        yield GW(app, c, double)


async def review(gw, gworld, body=None, key=None, who="ops"):
    headers = {"Idempotency-Key": key} if key else None
    r = await call(gw, gworld, who, "POST", "/orders/1042/refund", json=body or BIG, headers=headers)
    assert r.status_code == 202, r.text
    return r.json()


async def approve(gworld, approval_id, body=None):
    return await gworld.tenant.post(f"{A}/{approval_id}/approve", body if body is not None else {})


async def approval_row(engine, approval_id):
    async with engine.connect() as c:
        return (await c.execute(text("select * from approvals where id = cast(:i as uuid)"), {"i": approval_id})).one()


async def events(engine, approval_id):
    async with engine.connect() as c:
        return [r[0] for r in await c.execute(text("select event_type from audit_events where target_id = cast(:i as uuid) "
                                                   "order by created_at, event_type"), {"i": approval_id})]
    # Events written in one transaction share now(); ties are broken by name.


# ------------------------------------------------------------------ creation
async def test_review_creates_a_pending_approval_and_dispatches_nothing(gw, gworld, engine):
    body = await review(gw, gworld)
    assert set(body) == {"request_id", "approval_id", "status", "reason_code", "expires_at", "status_url", "existing"}
    assert body["status_url"] == f"/api/v1/agent/approvals/{body['approval_id']}" and body["existing"] is False
    assert gw.double.business_calls == []
    row = await approval_row(engine, body["approval_id"])
    assert row.status == "pending" and str(row.api_request_id) == body["request_id"]
    assert row.request == {"operation_id": "orders.refund", "method": "POST", "path_params": {"order_id": "1042"},
                           "body": BIG, "client_idempotency_key": None}
    assert [r["rule_id"] for r in row.review_requirements] == ["large"]
    assert row.policy_snapshot == [{"policy_id": gworld.policies["ops-refund"]["id"], "version": 1}]
    assert 295 <= (row.expires_at - row.created_at).total_seconds() <= 301
    assert await events(engine, body["approval_id"]) == ["approval.created"]
    dump = repr(row)
    assert gworld.tokens["ops"] not in dump


async def test_denied_requests_never_create_approvals(gw, gworld, engine):
    await call(gw, gworld, "scout", "POST", "/orders/1042/refund", json=BIG)
    await call(gw, gworld, "ops", "DELETE", "/orders/1042")
    async with engine.connect() as c:
        assert (await c.execute(text("select count(*) from approvals where organization_id = :o"), {"o": gworld.tenant.org_id})).scalar_one() == 0


async def test_approval_creation_fails_closed_when_its_audit_event_fails(gw, gworld, engine, monkeypatch):
    original = audit.record

    async def broken(session, ctx, **kw):
        if kw.get("event_type") == "approval.created":
            raise RuntimeError("audit down")
        return await original(session, ctx, **kw)

    monkeypatch.setattr(audit, "record", broken)
    r = await call(gw, gworld, "ops", "POST", "/orders/1042/refund", json=BIG)
    assert r.status_code == 503
    async with engine.connect() as c:
        assert (await c.execute(text("select count(*) from approvals where organization_id = :o"), {"o": gworld.tenant.org_id})).scalar_one() == 0


# ------------------------------------------------------------------ idempotency
async def test_same_key_and_request_returns_the_same_approval_and_conflicts_are_rejected(gw, gworld, engine):
    first = await review(gw, gworld, key="approval-key-0000001")
    again = await review(gw, gworld, key="approval-key-0000001")
    assert again["approval_id"] == first["approval_id"] and again["existing"] is True
    r = await call(gw, gworld, "ops", "POST", "/orders/1042/refund", json={"amount_cents": 7600, "currency": "USD"},
                   headers={"Idempotency-Key": "approval-key-0000001"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "idempotency_key_conflict"
    no_key_a, no_key_b = await review(gw, gworld), await review(gw, gworld)
    assert no_key_a["approval_id"] != no_key_b["approval_id"]  # without a key, every request is its own approval


async def test_concurrent_duplicate_creation_yields_one_approval(gw, gworld, engine):
    results = await asyncio.gather(*[call(gw, gworld, "ops", "POST", "/orders/1042/refund", json=BIG,
                                          headers={"Idempotency-Key": "concurrent-key-00001"}) for _ in range(6)])
    assert {r.status_code for r in results} == {202}
    assert len({r.json()["approval_id"] for r in results}) == 1
    async with engine.connect() as c:
        assert (await c.execute(text("select count(*) from approvals where organization_id = :o"), {"o": gworld.tenant.org_id})).scalar_one() == 1


async def test_an_executed_approval_is_not_repeated_by_the_original_request(gw, gworld, engine):
    first = await review(gw, gworld, key="repeat-key-000000001")
    assert (await approve(gworld, first["approval_id"])).json()["status"] == "executed"
    again = await review(gw, gworld, key="repeat-key-000000001")
    assert again["approval_id"] == first["approval_id"] and again["status"] == "executed"
    assert len(gw.double.business_calls) == 1


# ------------------------------------------------------------------ decisions
async def test_approval_executes_the_stored_request_exactly_once(gw, gworld, engine):
    a = await review(gw, gworld)
    r = await approve(gworld, a["approval_id"], {"note": "customer confirmed by phone"})
    assert r.status_code == 200 and r.json()["status"] == "executed" and r.json()["upstream_status"] == 200
    calls = gw.double.business_calls
    assert [(c.method, c.path, json.loads(c.body)) for c in calls] == [("POST", "/orders/1042/refund", BIG)]
    assert calls[0].headers["x-warden-agent-id"] == gworld.agents["ops"]["id"] and "x-warden-customer-id" not in calls[0].headers
    row = await approval_row(engine, a["approval_id"])
    assert row.decided_by == gworld.tenant.admin_id and row.decision_note == "customer confirmed by phone"
    async with engine.connect() as c:
        ex = (await c.execute(text("select decision, reason_code, execution_status, upstream_status from api_requests where id = :i"),
                              {"i": row.execution_request_id})).one()
    assert tuple(ex) == ("REVIEW", "review_approved", "confirmed_response", 200)
    assert await events(engine, a["approval_id"]) == ["approval.created", "approval.approved", "approval.execution_claimed", "approval.executed"]
    assert (await approve(gworld, a["approval_id"])).status_code == 409  # duplicate approval
    assert len(gw.double.business_calls) == 1


async def test_concurrent_approvals_execute_once(gw, gworld, engine):
    a = await review(gw, gworld)
    results = await asyncio.gather(*[approve(gworld, a["approval_id"]) for _ in range(6)])
    assert sorted(r.status_code for r in results) == [200] + [409] * 5
    assert len(gw.double.business_calls) == 1


async def test_concurrent_approve_and_reject_admit_one_decision(gw, gworld, engine):
    a = await review(gw, gworld)
    results = await asyncio.gather(approve(gworld, a["approval_id"]), gworld.tenant.post(f"{A}/{a['approval_id']}/reject", {}))
    statuses = {r.json().get("status") for r in results if r.status_code == 200}
    assert sorted(r.status_code for r in results) == [200, 409] and len(statuses) == 1
    assert len(gw.double.business_calls) == (1 if statuses == {"executed"} else 0)


async def test_rejected_approvals_never_execute(gw, gworld, engine):
    a = await review(gw, gworld)
    r = await gworld.tenant.post(f"{A}/{a['approval_id']}/reject", {"note": "not authorised"})
    assert r.status_code == 200 and r.json()["status"] == "rejected"
    assert (await approve(gworld, a["approval_id"])).status_code == 409
    assert gw.double.business_calls == []


async def test_expired_approvals_never_execute(gw, gworld, engine):
    a = await review(gw, gworld)
    async with engine.begin() as c:
        await c.execute(text("update approvals set created_at = now() - interval '10 minutes', expires_at = now() - interval '1 second' "
                             "where id = cast(:i as uuid)"), {"i": a["approval_id"]})
    assert (await gworld.tenant.client.get(f"{A}/{a['approval_id']}")).json()["status"] == "expired"  # lazily
    r = await approve(gworld, a["approval_id"])
    assert r.status_code == 200 and r.json()["status"] == "expired"
    assert gw.double.business_calls == [] and "approval.expired" in await events(engine, a["approval_id"])


async def test_decisions_accept_no_replacement_parameters(gw, gworld, engine):
    a = await review(gw, gworld)
    for body in ({"amount_cents": 100}, {"body": {"amount_cents": 1}}, {"note": "x", "path_params": {"order_id": "2045"}},
                 {"budget_cents": 99999}, {"note": "x" * 501}):
        assert (await approve(gworld, a["approval_id"], body)).status_code == 422, body
    raw = await gworld.tenant.client.post(f"{A}/{a['approval_id']}/approve", content=b'{"note":"a","note":"b"}',
                                          headers={**gworld.tenant.mutate_headers(), "Content-Type": "application/json"})
    assert raw.status_code == 422
    assert gw.double.business_calls == [] and (await approval_row(engine, a["approval_id"])).status == "pending"


async def test_tampered_stored_requests_are_invalidated(gw, gworld, engine):
    a = await review(gw, gworld)
    async with engine.begin() as c:  # substitute the amount directly in storage
        await c.execute(text("update approvals set request = jsonb_set(request, '{body,amount_cents}', '50000') where id = cast(:i as uuid)"),
                        {"i": a["approval_id"]})
    r = await approve(gworld, a["approval_id"])
    assert r.json()["status"] == "invalidated" and r.json()["status_reason"] == "integrity"
    assert gw.double.business_calls == []


async def test_administrators_need_session_csrf_and_the_same_organization(gw, gworld, make_tenant, new_client):
    a = await review(gw, gworld)
    other = await make_tenant()
    assert (await other.client.get(f"{A}/{a['approval_id']}")).status_code == 404
    assert (await other.post(f"{A}/{a['approval_id']}/approve", {})).status_code == 404
    assert (await other.client.get(A)).json() == []
    anon = new_client()
    assert (await anon.get(A)).status_code == 401 and (await anon.post(f"{A}/{a['approval_id']}/approve", json={})).status_code == 401
    t = gworld.tenant
    assert (await t.client.post(f"{A}/{a['approval_id']}/approve", json={}, headers={"Origin": ORIGIN})).status_code == 403
    assert (await t.client.post(f"{A}/{a['approval_id']}/approve", json={}, headers={"X-CSRF-Token": t.csrf, "Origin": "https://evil.example"})).status_code == 403
    agent = await gw.client.post(f"{A}/{a['approval_id']}/approve", json={}, headers={"Authorization": f"Bearer {gworld.tokens['ops']}"})
    assert agent.status_code == 401  # an agent can never approve its own request
    assert gw.double.business_calls == []


async def test_listing_filters_and_paginates(gw, gworld):
    a, b = await review(gw, gworld), await review(gw, gworld)
    await gworld.tenant.post(f"{A}/{b['approval_id']}/reject", {})
    t = gworld.tenant
    assert [x["id"] for x in (await t.client.get(A, params={"status": "pending"})).json()] == [a["approval_id"]]
    assert [x["id"] for x in (await t.client.get(A, params={"status": "rejected"})).json()] == [b["approval_id"]]
    assert len((await t.client.get(A, params={"limit": 1})).json()) == 1
    for bad in ({"status": "approved"}, {"limit": 101}):
        assert (await t.client.get(A, params=bad)).status_code == 422
    detail = (await t.client.get(f"{A}/{a['approval_id']}")).json()
    assert detail["body"] == BIG and detail["agent"]["name"] == "Ops Bot" and detail["service"]["slug"] == "merchanthub"


# ------------------------------------------------------------------ revalidation
async def test_a_policy_change_invalidates_the_pending_approval(gw, gworld, engine):
    a = await review(gw, gworld)
    pol = gworld.policies["ops-refund"]
    await gworld.tenant.patch(f"/api/v1/policies/{pol['id']}", {"expected_version": 1, "description": "edited"})  # version bump only
    r = await approve(gworld, a["approval_id"])
    assert r.json()["status"] == "invalidated" and r.json()["status_reason"] == "policy_changed"
    assert gw.double.business_calls == []


async def test_a_new_deny_always_blocks_execution(gw, gworld, engine):
    a = await review(gw, gworld)
    pol = gworld.policies["ops-refund"]
    rules = pol["rules"] + [{"id": "freeze", "effect": "deny", "conditions": []}]
    await gworld.tenant.patch(f"/api/v1/policies/{pol['id']}", {"expected_version": 1, "rules": rules})
    r = await approve(gworld, a["approval_id"])
    assert r.json()["status"] == "invalidated" and r.json()["status_reason"] == "explicit_deny"
    assert gw.double.business_calls == []


@pytest.mark.parametrize("change", ["credential", "agent_suspended", "endpoint_disabled", "service_disabled", "policy_disabled"])
async def test_authority_changes_before_execution_invalidate(gw, gworld, engine, change):
    a = await review(gw, gworld)
    t = gworld.tenant
    if change == "credential":
        await t.post(f"/api/v1/agents/{gworld.agents['ops']['id']}/credentials/{gworld.credentials['ops']['id']}/revoke")
    elif change == "agent_suspended":
        await t.post(f"/api/v1/agents/{gworld.agents['ops']['id']}/suspend")
    elif change == "endpoint_disabled":
        ep = next(e for e in (await t.client.get(f"/api/v1/services/{gworld.service_id}/endpoints")).json() if e["operation_id"] == "orders.refund")
        await t.patch(f"/api/v1/services/{gworld.service_id}/endpoints/{ep['id']}", {"enabled": False})
    elif change == "service_disabled":
        await t.patch(f"/api/v1/services/{gworld.service_id}", {"enabled": False})
    else:
        await t.post(f"/api/v1/policies/{gworld.policies['ops-refund']['id']}/disable", {"expected_version": 1})
    r = await approve(gworld, a["approval_id"])
    assert r.status_code == 200 and r.json()["status"] == "invalidated", r.text
    assert gw.double.business_calls == []


async def test_context_changes_are_revalidated(gw, gworld, engine):
    picky = gworld.policies["picky-delivered-only"]
    # make picky's read reviewable: allow delivered orders, review everything
    rules = picky["rules"] + [{"id": "check", "effect": "review", "conditions": []}]
    await gworld.tenant.patch(f"/api/v1/policies/{picky['id']}", {"expected_version": 1, "rules": rules})
    r = await call(gw, gworld, "picky", "GET", "/orders/1042")
    assert r.status_code == 202
    gw.double.contexts["1042"] = {"resource_type": "order", "resource_id": "1042", "owner_id": "customer_001", "status": "shipped"}
    out = await approve(gworld, r.json()["approval_id"])
    assert out.json()["status"] == "invalidated" and out.json()["status_reason"] == "no_matching_allow"
    assert gw.double.business_calls == []


# ------------------------------------------------------------------ outcomes
async def test_confirmed_no_effect_failure_marks_the_approval_failed(gw, gworld, engine):
    from app.core.database import create_session_factory
    from app.delegation.demo_seed import seed_endpoint_controls
    async with create_session_factory(engine)() as s, s.begin():
        await seed_endpoint_controls(s, gworld.tenant.org_id)  # MerchantHub's no-effect statuses for refunds
    a = await review(gw, gworld)
    gw.double.business = lambda request: json_response(409, {"error": {"code": "refund_exceeds_balance"}})
    r = await approve(gworld, a["approval_id"])
    assert r.json()["status"] == "failed" and r.json()["upstream_status"] == 409
    assert (await approve(gworld, a["approval_id"])).status_code == 409  # never retried


async def test_unknown_outcomes_are_never_reclaimed(gw, gworld, engine):
    a = await review(gw, gworld)

    def slow(request):
        raise httpx.ReadTimeout("slow")

    gw.double.business = slow
    r = await approve(gworld, a["approval_id"])
    assert r.json()["status"] == "unknown" and r.json()["execution_status"] == "unknown"
    gw.double.business = None
    assert (await approve(gworld, a["approval_id"])).status_code == 409
    assert len(gw.double.business_calls) == 1


async def test_an_unrecorded_outcome_leaves_the_approval_executing(gw, gworld, engine, monkeypatch):
    a = await review(gw, gworld)

    async def broken(self, *args, **kwargs):
        raise recorder_module.PersistenceFailure("outcome")

    monkeypatch.setattr(recorder_module.RequestRecorder, "outcome", broken)
    r = await approve(gworld, a["approval_id"])
    monkeypatch.undo()
    assert r.status_code == 500 and r.json()["status"] == "executing"
    assert (await approve(gworld, a["approval_id"])).status_code == 409  # possibly dispatched: never reclaimed
    assert len(gw.double.business_calls) == 1


async def test_claim_failure_rolls_back_and_dispatches_nothing(gw, gworld, engine, monkeypatch):
    a = await review(gw, gworld)
    original = audit.record

    async def broken(session, ctx, **kw):
        if kw.get("event_type") == "approval.execution_claimed":
            raise RuntimeError("audit down")
        return await original(session, ctx, **kw)

    monkeypatch.setattr(audit, "record", broken)
    r = await approve(gworld, a["approval_id"])
    monkeypatch.undo()
    assert r.status_code == 503 and gw.double.business_calls == []
    assert (await approval_row(engine, a["approval_id"])).status == "pending"  # still decidable
    assert (await approve(gworld, a["approval_id"])).json()["status"] == "executed"


# ------------------------------------------------------------------ agent status
async def test_agents_read_only_their_own_approvals(gw, gworld, engine):
    a = await review(gw, gworld)
    own = await gw.client.get(f"/api/v1/agent/approvals/{a['approval_id']}", headers={"Authorization": f"Bearer {gworld.tokens['ops']}"})
    assert own.status_code == 200 and own.json()["status"] == "pending" and "decision_note" not in own.json()
    other = await gw.client.get(f"/api/v1/agent/approvals/{a['approval_id']}", headers={"Authorization": f"Bearer {gworld.tokens['scout']}"})
    assert other.status_code == 404
    assert (await gw.client.get(f"/api/v1/agent/approvals/{a['approval_id']}")).status_code == 401
    await approve(gworld, a["approval_id"], {"note": "internal note"})
    done = (await gw.client.get(f"/api/v1/agent/approvals/{a['approval_id']}", headers={"Authorization": f"Bearer {gworld.tokens['ops']}"})).json()
    assert done["status"] == "executed" and done["upstream_status"] == 200 and "internal note" not in json.dumps(done)


async def test_independent_allow_is_unchanged(gw, gworld):
    r = await call(gw, gworld, "ops", "POST", "/orders/1042/refund", json={"amount_cents": 2500, "currency": "USD"})
    assert r.status_code == 200 and len(gw.double.business_calls) == 1
