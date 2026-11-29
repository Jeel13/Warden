"""Dashboard statistics: organization-scoped counts with documented semantics (instrumented upstream)."""
import httpx
import pytest
from sqlalchemy import text
from tests.integration.test_approvals import app, approve, gw, review  # noqa: F401  (fixtures)
from tests.integration.test_gateway import call, double, gworld  # noqa: F401  (fixtures)
pytestmark = pytest.mark.integration
S = "/api/v1/dashboard/summary"
async def traffic(gw, gworld):
    """2 ALLOW, 1 DENY, 1 rejected, 1 REVIEW that is approved and executed (one approval execution row)."""
    assert (await call(gw, gworld, "scout", "GET", "/products")).status_code == 200
    assert (await call(gw, gworld, "scout", "GET", "/inventory")).status_code == 200
    assert (await call(gw, gworld, "scout", "GET", "/orders/1042")).status_code == 403
    assert (await call(gw, gworld, "scout", "GET", "/orders/%2e%2e/x")).status_code == 400
    a = await review(gw, gworld)
    assert (await approve(gworld, a["approval_id"])).json()["status"] == "executed"
async def test_summary_counts_original_requests_once(gw, gworld):
    await traffic(gw, gworld)
    r = await gworld.tenant.client.get(S)
    assert r.status_code == 200
    body = r.json()
    assert body["requests"] == {"total": 5, "allow": 2, "deny": 1, "review": 1, "rejected": 1}
    assert body["approval_executions"] == {"total": 1}  # the execution is not a new agent submission
    assert body["approvals"] == {"pending": 0, "executing": 0, "unknown": 0}
    assert body["outcomes"] == {"unknown": 0, "unrecorded": 0}
    assert body["agents"]["active"] == body["agents"]["total"] == 4 and body["services"] == {"registered": 1, "enabled": 1}
    assert body["delegations"] == {"active": 0} and body["tasks"] == {"active": 0}
async def test_pending_and_uncertain_outcomes_are_current_state(gw, gworld, engine):
    await review(gw, gworld)
    def slow(request):
        raise httpx.ReadTimeout("slow", request=request)
    gw.double.business = slow
    assert (await call(gw, gworld, "scout", "GET", "/products")).status_code == 504
    gw.double.business = None
    ok = await call(gw, gworld, "scout", "GET", "/inventory")
    async with engine.begin() as c:  # an outcome that was never recorded, ten minutes ago
        await c.execute(text("update api_requests set execution_status = 'dispatching', upstream_status = null, "
                             "created_at = now() - interval '10 minutes' where id = cast(:i as uuid)"), {"i": ok.headers["x-request-id"]})
    body = (await gworld.tenant.client.get(S)).json()
    assert body["approvals"]["pending"] == 1 and body["outcomes"] == {"unknown": 1, "unrecorded": 1}
async def test_activity_buckets_cover_the_window_with_zeros(gw, gworld):
    await traffic(gw, gworld)
    day = (await gworld.tenant.client.get("/api/v1/dashboard/activity?window=24h")).json()
    assert day["bucket"] == "hour" and len(day["buckets"]) == 24
    totals = {k: sum(b[k] for b in day["buckets"]) for k in ("allow", "deny", "review", "rejected")}
    assert totals == {"allow": 2, "deny": 1, "review": 1, "rejected": 1}
    assert 1 <= sum(1 for b in day["buckets"] if any(b[k] for k in totals)) <= 2  # this hour (or the previous one at a boundary)
    week = (await gworld.tenant.client.get("/api/v1/dashboard/activity?window=7d")).json()
    assert week["bucket"] == "day" and len(week["buckets"]) == 7 and sum(b["allow"] for b in week["buckets"]) == 2
async def test_other_organizations_see_nothing(gw, gworld, make_tenant):
    await traffic(gw, gworld)
    other = await make_tenant()
    body = (await other.client.get(S)).json()
    assert body["requests"]["total"] == 0 and body["agents"]["total"] == 0 and body["approval_executions"]["total"] == 0
    act = (await other.client.get("/api/v1/dashboard/activity")).json()
    assert sum(b["allow"] + b["deny"] + b["review"] + b["rejected"] for b in act["buckets"]) == 0
async def test_authentication_and_validation(gw, gworld, new_client):
    anonymous = new_client()
    for path in (S, "/api/v1/dashboard/activity"):
        assert (await anonymous.get(path)).status_code == 401
        r = await gworld.tenant.client.get(path + "?window=1y")
        assert r.status_code == 422 and r.json()["error"]["code"] == "validation_error"
    agent = await gw.client.get(S, headers={"Authorization": f"Bearer {gworld.tokens['scout']}"})
    assert agent.status_code == 401  # agent credentials never reach administrator APIs
