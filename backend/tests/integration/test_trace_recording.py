"""The pipeline records a bounded trace at the checkpoints it reaches (instrumented upstream)."""
import httpx
import pytest
from sqlalchemy import text
from app.gateway.trace import explain
from tests.integration.test_approvals import BIG, app, approve, gw, review  # noqa: F401  (fixtures)
from tests.integration.test_gateway import G, call, double, gworld  # noqa: F401  (fixtures)
pytestmark = pytest.mark.integration
NA = "not_applicable"
async def row(engine, request_id):
    async with engine.connect() as c:
        return (await c.execute(text("select trace, origin, decision, reason_code, execution_status from api_requests "
                                     "where id = cast(:i as uuid)"), {"i": request_id})).one()
def stages(trace):
    return {s["stage"]: s["status"] for s in explain(trace)["stages"]}
async def test_an_allowed_read(gw, gworld, engine):
    r = await call(gw, gworld, "scout", "GET", "/products")
    assert r.status_code == 200
    t = await row(engine, r.headers["x-request-id"])
    assert t.origin == "agent"
    assert stages(t.trace) == {"authentication": "passed", "organization": "passed", "resolution": "passed", "validation": "passed",
                               "delegation": NA, "entitlement": NA, "resource": NA, "task": NA, "policy": "passed",
                               "budget": NA, "approval": NA, "dispatch": "passed"}
async def test_an_early_policy_denial(gw, gworld, engine):
    r = await call(gw, gworld, "scout", "GET", "/orders/1042")
    t = await row(engine, r.headers["x-request-id"])
    s = stages(t.trace)
    assert t.reason_code == "no_applicable_policy" and s["policy"] == "failed"
    assert s["resource"] == "unknown"  # never fetched, so never shown as passed
    assert s["budget"] == s["approval"] == s["dispatch"] == "not_reached" and gw.double.business_calls == []
async def test_a_denial_after_trusted_context(gw, gworld, engine):
    gw.double.contexts["1043"] = {"resource_type": "order", "resource_id": "1043", "owner_id": "customer_001", "status": "shipped"}
    r = await call(gw, gworld, "picky", "GET", "/orders/1043")
    s = stages((await row(engine, r.headers["x-request-id"])).trace)
    assert s["resource"] == "passed" and s["policy"] == "failed" and s["dispatch"] == "not_reached"
async def test_an_invalid_path_fails_resolution(gw, gworld, engine):
    r = await call(gw, gworld, "scout", "GET", "/orders/%2e%2e/products")
    assert r.status_code == 400
    s = stages((await row(engine, r.headers["x-request-id"])).trace)
    assert s["authentication"] == "passed" and s["resolution"] == "failed"
    assert s["validation"] == s["policy"] == s["dispatch"] == "not_reached" and s["delegation"] == NA
async def test_an_invalid_body_fails_validation(gw, gworld, engine):
    r = await call(gw, gworld, "ops", "POST", "/orders/1042/refund", json={"amount_cents": -1, "currency": "USD"})
    assert r.status_code == 422
    s = stages((await row(engine, r.headers["x-request-id"])).trace)
    assert s["resolution"] == "passed" and s["validation"] == "failed" and s["policy"] == "not_reached"
async def test_review_is_pending_and_execution_is_a_separate_traced_row(gw, gworld, engine):
    a = await review(gw, gworld)
    original = await row(engine, a["request_id"])
    s = stages(original.trace)
    assert s["policy"] == "review" and s["approval"] == "pending" and s["dispatch"] == "not_reached"
    r = await approve(gworld, a["approval_id"])
    assert r.json()["status"] == "executed"
    execution = await row(engine, r.json()["execution_request_id"])
    assert execution.origin == "approval_execution"
    e = stages(execution.trace)
    assert e["approval"] == "passed" and e["dispatch"] == "passed" and e["policy"] == "review"
    assert (await row(engine, a["request_id"])).trace == original.trace  # the original record is never rewritten
async def test_an_invalidated_execution_fails_the_approval_stage(gw, gworld, engine):
    a = await review(gw, gworld)
    p = gworld.policies["ops-refund"]
    await gworld.tenant.patch(f"/api/v1/policies/{p['id']}", {"expected_version": p["version"], "description": "changed"})
    view = await approve(gworld, a["approval_id"])
    assert view.json()["status"] == "invalidated"
    async with engine.connect() as c:
        exec_id = (await c.execute(text("select id from api_requests where origin = 'approval_execution' and organization_id = :o"),
                                   {"o": gworld.tenant.org_id})).scalar_one()
    s = stages((await row(engine, exec_id)).trace)
    assert s["approval"] == "failed" and s["dispatch"] == "not_reached"
async def test_an_unknown_outcome_is_unknown(gw, gworld, engine):
    def slow(request):
        raise httpx.ReadTimeout("slow", request=request)
    gw.double.business = slow
    r = await call(gw, gworld, "scout", "GET", "/products")
    assert r.status_code == 504
    t = await row(engine, r.headers["x-request-id"])
    assert t.execution_status == "unknown" and stages(t.trace)["dispatch"] == "unknown"
async def test_a_confirmed_upstream_error_is_a_failed_dispatch(gw, gworld, engine):
    gw.double.business = lambda request: httpx.Response(409, json={"error": {"code": "refund_exceeds_balance"}})
    r = await call(gw, gworld, "ops", "POST", "/orders/1042/refund", json={"amount_cents": 100, "currency": "USD"})
    assert r.status_code == 409
    assert stages((await row(engine, r.headers["x-request-id"])).trace)["dispatch"] == "failed"
