"""Gateway request explorer, request inspector and audit explorer (instrumented upstream)."""
import uuid
import pytest
from sqlalchemy import text
from app.audit.service import AuditContext, audit
from app.core.database import create_session_factory
from tests.integration.test_approvals import app, approve, gw, review  # noqa: F401  (fixtures)
from tests.integration.test_gateway import call, double, gworld  # noqa: F401  (fixtures)
pytestmark = pytest.mark.integration
R, E = "/api/v1/gateway-requests", "/api/v1/audit-events"
async def get(gworld, path, **params):
    return await gworld.tenant.client.get(path, params=params)
async def test_list_filters_and_links_approval_executions(gw, gworld):
    await call(gw, gworld, "scout", "GET", "/products")
    await call(gw, gworld, "scout", "GET", "/orders/1042")
    a = await review(gw, gworld)
    executed = (await approve(gworld, a["approval_id"])).json()
    rows = (await get(gworld, R)).json()
    assert len(rows) == 4 and rows[0]["origin"] == "approval_execution"  # newest first
    assert {r["origin"] for r in (await get(gworld, R, origin="agent")).json()} == {"agent"}
    original = next(r for r in rows if r["id"] == a["request_id"])
    execution = next(r for r in rows if r["id"] == executed["execution_request_id"])
    assert original["approval"] == {"id": a["approval_id"], "status": "executed", "role": "original"}
    assert execution["approval"]["role"] == "execution" and execution["dispatch"] == "sent" and original["dispatch"] == "no"
    assert [r["decision"] for r in (await get(gworld, R, decision="DENY")).json()] == ["DENY"]
    assert {r["agent"]["name"] for r in (await get(gworld, R, agent_id=gworld.agents["scout"]["id"])).json()} == {"Inventory Scout"}
    assert len((await get(gworld, R, operation_id="orders.refund")).json()) == 2
    assert len((await get(gworld, R, limit=1, offset=1)).json()) == 1
    assert all(r["trace_available"] for r in rows) and all(r["credential"]["purpose"] == "independent" for r in rows)
async def test_inspector_shows_evidence_trace_and_related_events(gw, gworld):
    a = await review(gw, gworld)
    detail = (await get(gworld, f"{R}/{a['request_id']}")).json()
    assert detail["decision"] == "REVIEW" and detail["reason_code"] == "review_required"
    assert detail["evidence"] and detail["evidence"][0]["policy_name"] == "ops-refund"
    assert detail["trace"]["available"] and {s["stage"]: s["status"] for s in detail["trace"]["stages"]}["approval"] == "pending"
    assert {"gateway.decision", "approval.created"} <= {e["event_type"] for e in detail["audit_events"]}
    assert detail["reservation"] is None and detail["dispatch"] == "no"
    assert "body" not in detail and "request" not in detail  # bodies are never stored on gateway requests
async def test_unknown_outcomes_are_shown_as_possibly_dispatched(gw, gworld, engine):
    import httpx
    def slow(request):
        raise httpx.ReadTimeout("slow", request=request)
    gw.double.business = slow
    r = await call(gw, gworld, "scout", "GET", "/products")
    detail = (await get(gworld, f"{R}/{r.headers['x-request-id']}")).json()
    assert detail["execution_status"] == "unknown" and detail["dispatch"] == "possibly"
    assert [x["id"] for x in (await get(gworld, R, execution_status="unknown")).json()] == [detail["id"]]
async def test_historical_requests_without_a_trace(gw, gworld, engine):
    r = await call(gw, gworld, "scout", "GET", "/products")
    async with engine.begin() as c:
        await c.execute(text("update api_requests set trace = null where id = cast(:i as uuid)"), {"i": r.headers["x-request-id"]})
    detail = (await get(gworld, f"{R}/{r.headers['x-request-id']}")).json()
    assert detail["trace"] == {"available": False, "stages": []} and detail["trace_available"] is False
    assert detail["execution_status"] == "confirmed_response"  # what the columns prove is still shown
@pytest.mark.parametrize("params", [{"limit": 0}, {"limit": 101}, {"offset": -1}, {"decision": "MAYBE"}, {"agent_id": "nope"},
                                    {"operation_id": "Orders;drop"}, {"execution_status": "done"}, {"since": "2026-11-29T10:00:00"},
                                    {"since": "2026-11-29T10:00:00Z", "until": "2026-11-29T09:00:00Z"},
                                    {"since": "2026-01-01T00:00:00Z", "until": "2026-11-29T00:00:00Z"}])
async def test_invalid_request_filters_are_rejected(gworld, params):
    r = await get(gworld, R, **params)
    assert r.status_code == 422 and r.json()["error"]["code"] == "validation_error"
@pytest.mark.parametrize("params", [{"event_type": "Gateway"}, {"category": "a.b"}, {"actor_type": "robot"}, {"decision": "x"},
                                    {"until": "yesterday"}])
async def test_invalid_audit_filters_are_rejected(gworld, params):
    r = await get(gworld, E, **params)
    assert r.status_code == 422
async def test_other_organizations_see_nothing(gw, gworld, make_tenant):
    r = await call(gw, gworld, "scout", "GET", "/products")
    other = await make_tenant()
    assert (await other.client.get(R)).json() == []
    mine = {e["id"] for e in (await get(gworld, E)).json()}
    theirs = (await other.client.get(E)).json()
    assert [e["event_type"] for e in theirs] == ["auth.login_succeeded"] and not mine & {e["id"] for e in theirs}
    assert (await other.client.get(f"{R}/{r.headers['x-request-id']}")).status_code == 404
    event = (await get(gworld, E)).json()[0]["id"]
    assert (await other.client.get(f"{E}/{event}")).status_code == 404
    assert (await other.client.get(f"{R}/{uuid.uuid4()}")).status_code == 404
async def test_authentication_is_required(gw, gworld, new_client):
    anonymous = new_client()
    for path in (R, E, f"{R}/{uuid.uuid4()}", f"{E}/{uuid.uuid4()}"):
        assert (await anonymous.get(path)).status_code == 401
        agent = await gw.client.get(path, headers={"Authorization": f"Bearer {gworld.tokens['scout']}"})
        assert agent.status_code == 401
async def test_audit_filters_actor_names_and_links(gw, gworld):
    await call(gw, gworld, "scout", "GET", "/products")
    await call(gw, gworld, "scout", "GET", "/orders/1042")
    a = await review(gw, gworld)
    await approve(gworld, a["approval_id"])
    events = (await get(gworld, E, category="approval")).json()
    assert {e["event_type"] for e in events} >= {"approval.created", "approval.approved", "approval.executed"}
    approved = next(e for e in events if e["event_type"] == "approval.approved")
    assert approved["actor"]["type"] == "admin" and approved["actor"]["name"] == gworld.tenant.username
    assert approved["target_type"] == "approval" and approved["target_id"] == a["approval_id"]
    denials = (await get(gworld, E, event_type="gateway.decision", decision="DENY")).json()
    assert len(denials) == 1 and denials[0]["actor"]["name"] == "Inventory Scout" and denials[0]["metadata"]["reason_code"] == "no_applicable_policy"
    assert {e["metadata"]["operation_id"] for e in (await get(gworld, E, operation_id="orders.refund")).json()} == {"orders.refund"}
    detail = (await get(gworld, f"{E}/{denials[0]['id']}")).json()
    assert detail["details"]["evidence"] == [] and detail["request_id"] == denials[0]["request_id"]
    by_target = (await get(gworld, E, target_id=a["approval_id"])).json()
    assert by_target and all(e["target_id"] == a["approval_id"] for e in by_target)
async def test_secret_looking_keys_are_redacted_on_read(gworld, engine):
    async with create_session_factory(engine)() as s, s.begin():  # bypass the write-time validator, as a legacy row would
        await s.execute(text("insert into audit_events (organization_id, actor_type, event_type, metadata, details) values "
                             "(:o, 'system', 'test.legacy', cast(:m as jsonb), cast(:d as jsonb))"),
                        {"o": gworld.tenant.org_id, "m": '{"api_token": "wda_leak", "ok": 1}',
                         "d": '{"nested": {"password": "pw", "safe": "x"}, "list": [{"secret_ref": "s"}]}'})
    row = (await get(gworld, E, event_type="test.legacy")).json()[0]
    assert row["metadata"] == {"api_token": "[redacted]", "ok": 1}
    detail = (await get(gworld, f"{E}/{row['id']}")).json()
    assert detail["details"] == {"nested": {"password": "[redacted]", "safe": "x"}, "list": [{"secret_ref": "[redacted]"}]}
    assert "wda_leak" not in str(detail) and "pw" not in str(detail["details"]["nested"].values())
async def test_credential_issuance_audit_never_contains_the_token(gworld):
    events = (await get(gworld, E, category="credential")).json()
    assert events and not any("wda_" in str(e) for e in events)
    for token in gworld.tokens.values():
        assert token not in str(events)
