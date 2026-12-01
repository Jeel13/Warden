"""Specification 10, checkpoint 2: the fixed scenario runner, session-scoped evidence and their idempotency, against
the real Warden pipeline and the real isolated MerchantHub. Visitors share one organization, so every check here is
about session ownership, never organization membership."""
import asyncio
import uuid
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text
from app.demo import runner as runner_module
from app.demo.models import DemoSession
from tests.integration.conftest import ORIGIN
from tests.integration.delegation_support import approve as customer_approve, customer_login
from tests.integration.demo_support import CODE, S, acquire, app, client, demo_settings, live, row  # noqa: F401  (fixtures)

pytestmark = pytest.mark.integration
SECRET_PREFIXES = ("wda_", "wds_", "wcs_", "wdc_", "wdv_", "$argon2", "scrypt$")
STEPS = list(runner_module.ORDER)


class Visitor:
    """A browser: the visitor cookie, the CSRF token from memory and the exact Origin."""

    def __init__(self, app_, c: AsyncClient, csrf: str) -> None:
        self.app, self.c, self.csrf, self.texts = app_, c, csrf, []

    async def get(self, path: str):
        r = await self.c.get(path)
        self.texts.append(r.text)
        return r

    async def post(self, path: str, json=None):
        r = await self.c.post(path, headers={"X-CSRF-Token": self.csrf}, json=json)
        self.texts.append(r.text)
        return r

    async def step(self, name: str):
        return await self.post(f"/api/v1/demo/steps/{name}")

    async def session(self) -> dict:
        r = await self.get(S)
        assert r.status_code == 200, r.text
        return r.json()

    async def consent(self, approve_it: bool = True):
        """The customer signs in on the real consent API with the session's fictional credentials."""
        view = await self.session()
        consent_id = view["consent_path"].rsplit("/", 1)[1]
        login, customer = await customer_login(self.app, consent_id, view["customer"]["username"], view["customer"]["password"])
        assert login.status_code == 200, login.text
        if approve_it:
            assert (await customer_approve(customer, consent_id)).status_code == 200
        else:
            scope = (await customer.client.get(f"/api/v1/customer/consents/{consent_id}")).json()["scope_hash"]
            r = await customer.client.post(f"/api/v1/customer/consents/{consent_id}/reject", json={"scope_hash": scope},
                                           headers=customer.headers())
            assert r.status_code == 200, r.text


async def start(app_) -> Visitor:
    c = client(app_)
    r = await acquire(c)
    assert r.status_code == 201, r.text
    v = Visitor(app_, c, r.json()["csrf_token"])
    v.texts.append(r.text)
    return v


async def run_until(v: Visitor, last: str) -> dict:
    """Runs every step up to and including `last`, with the visitor's consent and decisions where needed."""
    results = {}
    for name in STEPS[: STEPS.index(last) + 1]:
        if name == "complete_delegation":
            waiting = await v.step(name)
            assert waiting.status_code == 200 and waiting.json()["state"] == "waiting_for_customer", waiting.text
            await v.consent()
        r = await v.step(name)
        assert r.status_code == 200, (name, r.text)
        body = r.json()
        if body["state"] == "awaiting_decision":
            verb = runner_module.BY_ID[name].decision
            d = await v.post(f"/api/v1/demo/approvals/{body['approval_id']}/{verb}")
            assert d.status_code == 200, d.text
            body = d.json()
        assert body["state"] == "done", (name, body)
        results[name] = body
    return results


async def count(engine, sql: str, **params) -> int:
    async with engine.connect() as conn:
        return (await conn.execute(text(sql), params)).scalar_one()


def gateway_calls(result: dict) -> list[dict]:
    return [c for c in result["calls"] if c["path"].startswith("/gateway/")]


# ------------------------------------------------------------------ the full scenario
async def test_full_scenario_uses_real_decisions_and_matches_the_stored_records(app, engine, hub):
    v = await start(app)
    try:
        before = await v.step("complete_delegation")
        assert before.status_code == 409 and before.json()["error"]["code"] == "demo_step_out_of_order"
        results = await run_until(v, STEPS[-1])
        session = await live(app)
        own = session.fixtures["orders"]["own"]

        def only(name):
            calls = gateway_calls(results[name])
            assert len(calls) == 1, calls
            return calls[0]

        assert (only("scout_inventory")["status"], only("scout_inventory")["gateway"]["decision"]) == (200, "ALLOW")
        assert (only("scout_revenue")["status"], only("scout_revenue")["gateway"]["decision"]) == (403, "DENY")
        assert results["request_delegation"]["calls"][0]["status"] == 201
        assert [c["status"] for c in results["complete_delegation"]["calls"]] == [200, 201]
        own_order = only("own_order")
        assert own_order["status"] == 200 and own_order["body"]["customer_id"] == session.fixtures["customers"]["own"]
        assert (only("other_order")["status"], only("other_order")["gateway"]["decision"]) == (403, "DENY")
        small = gateway_calls(results["refund_small"])[0]
        assert small["status"] == 201 and small["gateway"]["decision"] == "ALLOW"
        review = gateway_calls(results["refund_review_approve"])[0]
        assert review["status"] == 202 and review["gateway"]["decision"] == "REVIEW"
        approved = results["refund_review_approve"]["decision_record"] if "decision_record" in results["refund_review_approve"] \
            else results["refund_review_approve"]["decision"]
        assert approved["approval_status"] == "executed" and approved["execution_status"] == "confirmed_response"
        rejected = results["refund_review_reject"]["decision"]
        assert rejected["approval_status"] == "rejected"
        over = gateway_calls(results["refund_over_limit"])[0]
        assert over["status"] == 403 and over["gateway"]["reason_code"] == "amount_limit_exceeded"
        assert results["revoke_delegation"]["calls"][0]["status"] == 200
        assert [c["status"] for c in results["use_revoked"]["calls"]] == [401, 401]

        # Every displayed decision is the stored pipeline record, field for field.
        recorded = [c for r in results.values() for c in gateway_calls(r) if c.get("gateway")]
        async with engine.connect() as conn:
            for call in recorded:
                stored = (await conn.execute(text("select decision, reason_code, execution_status, upstream_status from api_requests "
                                                  "where id = :i"), {"i": call["request_id"]})).one()
                g = call["gateway"]
                assert tuple(stored) == (g["decision"], g["reason_code"], g["execution_status"], g["upstream_status"])
        listed = (await v.get("/api/v1/demo/requests")).json()
        listed_ids = {x["id"] for x in listed}
        assert {c["request_id"] for c in recorded} | {approved["execution_request_id"]} <= listed_ids
        assert any(x["origin"] == "approval_execution" for x in listed)
        for request_id in listed_ids:
            inspected = await v.get(f"/api/v1/demo/requests/{request_id}")
            assert inspected.status_code == 200 and inspected.json()["trace"] is not None
        view = await v.session()
        assert view["completed"] is True and view["next_step"] is None
        assert all(s["state"] == "done" for s in view["steps"])
        delegation = (await v.get("/api/v1/demo/delegation")).json()["delegation"]
        assert delegation["status"] == "revoked" and delegation["subject"] == session.fixtures["customers"]["own"]
        assert delegation["budget"]["consumed_cents"] == 10000 and len(delegation["tasks"]) == 4
        audit = (await v.get("/api/v1/demo/audit")).json()
        operator_actions = [e for e in audit if e["event_type"] == "demo.operator_action"]
        assert {e["metadata"]["action"] for e in operator_actions} >= {"approval_approved", "approval_rejected", "delegation_revoked"}
        assert all(e["metadata"]["demo_session_id"] == str(session.id) for e in operator_actions)
        assert all("actor_id" not in e for e in audit)
        # MerchantHub: exactly the two executed refunds on this session's own order, nothing else.
        refunds = await hub.sql("select order_id, amount_cents from refunds where order_id = :o order by amount_cents", o=own)
        assert [tuple(x) for x in refunds] == [(own, 2500), (own, 7500)]
        assert not any(p in t for t in v.texts for p in SECRET_PREFIXES)
    finally:
        await v.c.aclose()


# ------------------------------------------------------------------ idempotency
async def test_duplicate_and_concurrent_clicks_execute_a_step_once(app, engine, hub):
    v = await start(app)
    try:
        await run_until(v, "other_order")
        session = await live(app)
        responses = await asyncio.gather(*(v.step("refund_small") for _ in range(5)))
        assert all(r.status_code == 200 for r in responses), [r.text for r in responses]
        bodies = [r.json() for r in responses]
        assert sorted(b["replayed"] for b in bodies) == [False, True, True, True, True]
        assert len({b["calls"][-1]["request_id"] for b in bodies}) == 1  # the same recorded result each time
        again = await v.step("refund_small")  # a later retry (refresh, network retry)
        assert again.json()["replayed"] is True
        own = session.fixtures["orders"]["own"]
        assert [tuple(x) for x in await hub.sql("select amount_cents from refunds where order_id = :o", o=own)] == [(2500,)]
        assert await count(engine, "select count(*) from task_grants where delegation_id = :d", d=session.delegation_id) == 1
        assert await count(engine, "select count(*) from api_requests where delegation_id = :d and operation_id = 'orders.refund'",
                           d=session.delegation_id) == 1
        assert bodies[0]["idempotency_key"] == f"demo-{session.id}-refund_small"
    finally:
        await v.c.aclose()


async def test_decisions_are_idempotent_and_fixed_to_their_step(app, engine):
    v = await start(app)
    try:
        await run_until(v, "refund_small")
        pending = (await v.step("refund_review_approve")).json()
        assert pending["state"] == "awaiting_decision"
        approval_id = pending["approval_id"]
        early = await v.step("refund_review_reject")
        assert early.status_code == 409 and early.json()["error"]["code"] == "demo_step_out_of_order"  # decide first
        wrong = await v.post(f"/api/v1/demo/approvals/{approval_id}/reject")
        assert wrong.status_code == 409 and wrong.json()["error"]["code"] == "demo_step_out_of_order"
        decisions = await asyncio.gather(*(v.post(f"/api/v1/demo/approvals/{approval_id}/approve") for _ in range(4)))
        assert all(d.status_code == 200 for d in decisions)
        assert sorted(d.json()["replayed"] for d in decisions) == [False, True, True, True]
        assert await count(engine, "select count(*) from api_requests where origin = 'approval_execution' and id in "
                                   "(select execution_request_id from approvals where id = :a)", a=approval_id) == 1
        assert await count(engine, "select count(*) from audit_events where event_type = 'demo.operator_action' "
                                   "and metadata->>'action' = 'approval_approved' and metadata->>'target_id' = :a", a=approval_id) == 1
        assert (await v.post(f"/api/v1/demo/approvals/{uuid.uuid4()}/approve")).status_code == 404
        assert (await v.post(f"/api/v1/demo/approvals/{approval_id}/execute")).status_code == 422
    finally:
        await v.c.aclose()


async def test_out_of_order_unknown_and_parameterized_steps_are_refused(app, engine):
    v = await start(app)
    try:
        for name in ("own_order", "refund_small", "revoke_delegation", "use_revoked"):
            r = await v.step(name)
            assert r.status_code == 409 and r.json()["error"]["code"] == "demo_step_out_of_order", name
        assert (await v.step("delete_everything")).status_code == 422
        assert (await v.post("/api/v1/demo/steps/scout_inventory", json={"path": "/internal/identity/assertions"})).status_code == 422
        assert (await v.c.post("/api/v1/demo/steps/scout_inventory")).status_code == 403  # CSRF required
        assert await count(engine, "select count(*) from api_requests where credential_id in "
                                   "(select (e->>'credential_id')::uuid from demo_sessions, jsonb_array_elements(credential_ids) e "
                                   "where status = 'active')") == 0
    finally:
        await v.c.aclose()


async def test_a_refresh_restores_the_recorded_progress(app):
    v = await start(app)
    try:
        await run_until(v, "own_order")
        jar = v.c.cookies
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://localhost", headers={"Origin": ORIGIN},
                               cookies=jar) as reloaded:
            view = (await reloaded.get(S)).json()
        states = {s["id"]: s["state"] for s in view["steps"]}
        assert [states[n] for n in STEPS[:5]] == ["done"] * 5 and states["other_order"] == "ready"
        assert view["next_step"] == "other_order" and view["csrf_token"] == v.csrf and view["delegation_id"]
        assert view["steps"][0]["calls"][0]["gateway"]["decision"] == "ALLOW"
        assert view["customer"]["password"]  # still shown to this visitor; never stored
    finally:
        await v.c.aclose()


async def test_an_unknown_outcome_is_recorded_and_never_retried(app, engine, hub, monkeypatch):
    v = await start(app)
    try:
        await run_until(v, "other_order")
        session = await live(app)
        original = app.state.demo.runner._call

        async def response_lost(method, path, token, body=None, key=None):
            result = await original(method, path, token, body, key)  # Warden really executes it...
            if path.endswith("/refund"):
                raise runner_module.CallUnknown  # ...but the runner never sees the answer
            return result
        monkeypatch.setattr(app.state.demo.runner, "_call", response_lost)
        r = await v.step("refund_small")
        assert r.status_code == 200 and r.json()["state"] == "unknown"
        monkeypatch.setattr(app.state.demo.runner, "_call", original)
        again = await v.step("refund_small")
        assert again.json()["state"] == "unknown" and again.json()["replayed"] is True
        nxt = await v.step("refund_review_approve")
        assert nxt.status_code == 409  # the scenario does not continue past an unknown outcome
        assert await count(engine, "select count(*) from api_requests where delegation_id = :d and operation_id = 'orders.refund'",
                           d=session.delegation_id) == 1
        own = session.fixtures["orders"]["own"]
        assert len(await hub.sql("select 1 from refunds where order_id = :o", o=own)) == 1
        listed = (await v.get("/api/v1/demo/requests")).json()
        assert any(x["operation_id"] == "orders.refund" for x in listed)  # the real outcome is still inspectable
    finally:
        await v.c.aclose()


# ------------------------------------------------------------------ lifecycle during execution
async def test_a_session_expiring_during_a_step_stops_before_the_next_call(app, engine, hub, monkeypatch):
    v = await start(app)
    try:
        await run_until(v, "other_order")
        session = await live(app)
        original = app.state.demo.runner._call

        async def expire_after_task(method, path, token, body=None, key=None):
            result = await original(method, path, token, body, key)
            if path == "/api/v1/agent/task-grants":
                async with engine.begin() as conn:
                    await conn.execute(text("update demo_sessions set expires_at = now() - interval '1 second' where id = :i"),
                                       {"i": session.id})
            return result
        monkeypatch.setattr(app.state.demo.runner, "_call", expire_after_task)
        r = await v.step("refund_small")
        assert r.status_code == 401 and r.json()["error"]["code"] == "demo_session_ended"
        stored = await row(engine, session.id)
        assert stored.steps["refund_small"]["state"] == "interrupted"
        assert await count(engine, "select count(*) from api_requests where delegation_id = :d and operation_id = 'orders.refund'",
                           d=session.delegation_id) == 0
        assert (await v.get(S)).status_code == 401
        stored = await row(engine, session.id)
        assert stored.status == "ended" and stored.end_reason == "expired" and stored.warden_cleanup_done
        assert not await hub.sql("select 1 from refunds where order_id = :o", o=session.fixtures["orders"]["own"])
    finally:
        await v.c.aclose()


async def test_ending_waits_for_an_in_flight_step(app, engine, monkeypatch):
    v = await start(app)
    try:
        session = await live(app)
        original = app.state.demo.runner._call
        entered = asyncio.Event()

        async def slow(method, path, token, body=None, key=None):
            entered.set()
            await asyncio.sleep(0.5)
            return await original(method, path, token, body, key)
        monkeypatch.setattr(app.state.demo.runner, "_call", slow)
        step = asyncio.create_task(v.step("scout_inventory"))
        await entered.wait()
        ended = await v.post(f"{S}/end")
        assert ended.status_code == 204
        assert (await step).json()["state"] == "done"  # completed and recorded before the session ended
        stored = await row(engine, session.id)
        assert stored.status == "ended" and stored.steps["scout_inventory"]["state"] == "done"
    finally:
        await v.c.aclose()


async def test_cleanup_rejects_a_pending_approval_and_transfers_nothing_to_the_next_visitor(app, engine):
    first = await start(app)
    try:
        await run_until(first, "refund_small")
        pending = (await first.step("refund_review_approve")).json()
        old = await live(app)
        old_requests = [x["id"] for x in (await first.get("/api/v1/demo/requests")).json()]
        assert (await first.post(f"{S}/end")).status_code == 204
    finally:
        await first.c.aclose()
    async with engine.connect() as conn:
        a = (await conn.execute(text("select status, decision_note from approvals where id = :i"), {"i": pending["approval_id"]})).one()
    assert tuple(a) == ("rejected", "demo session ended")

    second = await start(app)
    try:
        # Known identifiers of the previous session are refused on every visitor route.
        assert (await second.post(f"/api/v1/demo/approvals/{pending['approval_id']}/approve")).status_code == 404
        assert (await second.get(f"/api/v1/demo/approvals/{pending['approval_id']}")).status_code == 404
        for request_id in old_requests:
            assert (await second.get(f"/api/v1/demo/requests/{request_id}")).status_code == 404
        assert (await second.get("/api/v1/demo/requests")).json() == []
        assert (await second.get("/api/v1/demo/delegation")).json() == {"delegation": None}
        audit_text = (await second.get("/api/v1/demo/audit")).text
        for identifier in (str(old.id), str(old.delegation_id), pending["approval_id"], *old_requests):
            assert identifier not in audit_text
        view = await second.session()
        assert all(s["state"] in ("ready", "locked") for s in view["steps"])  # no progress carried over
        assert view["fixtures"]["orders"] != old.fixtures["orders"]
        assert (await second.step("scout_inventory")).json()["replayed"] is False
    finally:
        await second.c.aclose()


async def test_rejected_consent_stops_the_scenario(app):
    v = await start(app)
    try:
        await run_until(v, "request_delegation")
        await v.consent(approve_it=False)
        r = await v.step("complete_delegation")
        assert r.status_code == 200 and r.json()["state"] == "failed"
        assert (await v.step("own_order")).status_code == 409
        view = await v.session()
        assert view["next_step"] == "complete_delegation" and view["delegation_id"] is None
    finally:
        await v.c.aclose()


async def test_only_the_session_customer_can_consent(app, hub):
    v = await start(app)
    try:
        await run_until(v, "request_delegation")
        view = await v.session()
        consent_id = view["consent_path"].rsplit("/", 1)[1]
        other = view["fixtures"]["customers"]["other"]
        login, _ = await customer_login(app, consent_id, other, view["customer"]["password"])
        assert login.status_code == 401  # the other fictional customer has no password at all
        login, _ = await customer_login(app, consent_id, "customer_001", view["customer"]["password"])
        assert login.status_code == 401
    finally:
        await v.c.aclose()


# ------------------------------------------------------------------ visitors are not administrators
async def test_visitor_cookie_cannot_reach_administrator_mutations(app):
    v = await start(app)
    try:
        await run_until(v, "refund_small")
        pending = (await v.step("refund_review_approve")).json()
        session = await live(app)
        for path in (f"/api/v1/approvals/{pending['approval_id']}/approve", f"/api/v1/approvals/{pending['approval_id']}/reject",
                     f"/api/v1/delegations/{session.delegation_id}/revoke", "/api/v1/agents", "/api/v1/policies"):
            r = await v.post(path, json={})
            assert r.status_code in (401, 403), (path, r.status_code)
        for path in (f"/api/v1/gateway-requests/{pending['calls'][-1]['request_id']}", f"/api/v1/approvals/{pending['approval_id']}",
                     f"/api/v1/delegations/{session.delegation_id}", "/api/v1/audit-events"):
            assert (await v.get(path)).status_code == 401, path
    finally:
        await v.c.aclose()


async def test_no_credentials_or_hashes_reach_the_visitor(app, engine, demo_settings):
    v = await start(app)
    try:
        await run_until(v, "refund_over_limit")
        for path in ("/api/v1/demo/requests", "/api/v1/demo/delegation", "/api/v1/demo/audit", S):
            await v.get(path)
        for x in (await v.get("/api/v1/demo/requests")).json():
            await v.get(f"/api/v1/demo/requests/{x['id']}")
        session = await live(app)
        for approval_id in session.approval_ids:
            await v.get(f"/api/v1/demo/approvals/{approval_id}")
        async with engine.connect() as conn:
            hashes = [h for (h,) in await conn.execute(text("select token_hash from credentials where created_at > now() - interval '1 hour'"))]
            admin_hashes = [h for (h,) in await conn.execute(text("select password_hash from administrators"))]
            stored = (await conn.execute(text("select row_to_json(d)::text from demo_sessions d where id = :i"), {"i": session.id})).scalar_one()
        vault = app.state.demo.vault[session.id]
        secrets = [*vault["tokens"].values(), vault["delegated"], *vault["tasks"].values(), *hashes, *admin_hashes,
                   demo_settings.merchanthub_service_credential.get_secret_value(), v.c.cookies.get("warden_demo")]
        everything = "\n".join(v.texts)
        for secret in secrets:
            assert secret and secret not in everything
        assert not any(p in everything for p in SECRET_PREFIXES)
        for secret in [*vault["tokens"].values(), vault["delegated"], *vault["tasks"].values(), vault["customer_password"]]:
            assert secret not in stored  # progress records hold no credentials either
        assert '"decided_by": "demo-operator"' in everything.replace('":"', '": "') or "demo-operator" in everything
    finally:
        await v.c.aclose()


# ------------------------------------------------------------------ operational limits
async def test_session_creation_is_bounded_per_hour(app, engine, demo_settings):
    from app.main import create_app
    limited = create_app(demo_settings.model_copy(update={"demo_max_sessions_per_hour": 2}), engine)
    async with engine.begin() as conn:
        await conn.execute(text("delete from demo_sessions where status not in ('provisioning', 'active')"))
    for _ in range(2):
        async with client(limited) as c:
            r = await acquire(c)
            assert r.status_code == 201, r.text
            assert (await c.post(f"{S}/end", headers={"X-CSRF-Token": r.json()["csrf_token"]})).status_code == 204
    async with client(limited) as c:
        avail = (await c.get("/api/v1/demo/availability")).json()
        assert avail["available"] is False and avail["reason"] == "capacity" and avail["retry_after_seconds"] > 0
        r = await acquire(c)
        assert r.status_code == 429 and r.json()["error"]["code"] == "demo_capacity_reached"
        assert int(r.headers["retry-after"]) > 0
    async with limited.state.session_factory() as s:
        assert await s.scalar(select(DemoSession).where(DemoSession.status.in_(("provisioning", "active")))) is None


async def test_every_visitor_route_requires_the_visitor_session(app):
    """Enumerates the mounted demo routes: only availability and acquisition work without the visitor cookie."""
    public = {("/api/v1/demo/availability", "GET"), ("/api/v1/demo/session", "POST")}
    from tests.unit.test_scope import flatten
    routes = [(r.path, m) for r in flatten(app.routes) if getattr(r, "path", "").startswith("/api/v1/demo")
              for m in getattr(r, "methods", set()) - {"HEAD", "OPTIONS"}]
    assert len(routes) == 11
    fill = {"{step_id}": "scout_inventory", "{approval_id}": str(uuid.uuid4()), "{verb}": "approve", "{api_request_id}": str(uuid.uuid4())}
    async with client(app) as anonymous:
        for path, method in routes:
            if (path, method) in public:
                continue
            concrete = path
            for k, val in fill.items():
                concrete = concrete.replace(k, val)
            r = await anonymous.request(method, concrete, headers={"X-CSRF-Token": "x"})
            assert r.status_code == 401 and r.json()["error"]["code"] == "demo_session_ended", (method, path, r.status_code)


async def test_an_unknown_decision_outcome_is_never_retried(app, engine, monkeypatch):
    v = await start(app)
    try:
        await run_until(v, "refund_small")
        approval_id = (await v.step("refund_review_approve")).json()["approval_id"]
        gateway = app.state.gateway
        original = gateway.execute_approval

        async def slow(*args, **kwargs):
            await asyncio.sleep(0.3)
            return await original(*args, **kwargs)  # still executes exactly once, after the runner stopped waiting
        monkeypatch.setattr(gateway, "execute_approval", slow)
        monkeypatch.setattr(runner_module, "CALL_TIMEOUT_SECONDS", 0.05)
        r = await v.post(f"/api/v1/demo/approvals/{approval_id}/approve")
        assert r.status_code == 200 and r.json()["state"] == "unknown" and r.json()["decision"]["state"] == "unknown"
        await asyncio.sleep(0.6)  # the shielded execution finishes on its own
        again = await v.post(f"/api/v1/demo/approvals/{approval_id}/approve")
        assert again.json()["replayed"] is True and again.json()["state"] == "unknown"
        assert (await v.step("refund_review_reject")).status_code == 409
        async with engine.connect() as conn:
            status = (await conn.execute(text("select status from approvals where id = :i"), {"i": approval_id})).scalar_one()
            executions = (await conn.execute(text("select count(*) from api_requests where origin = 'approval_execution' and "
                                                  "id in (select execution_request_id from approvals where id = :i)"), {"i": approval_id})).scalar_one()
        assert status == "executed" and executions == 1  # Warden's own record is authoritative; nothing ran twice
    finally:
        await v.c.aclose()


# ------------------------------------------------------------------ checkpoint 3 verifications
async def test_only_one_process_can_serve_the_demonstration(app, engine, demo_settings):
    from app.main import create_app
    second = create_app(demo_settings, engine)
    await app.state.demo.claim_single_process()
    try:
        with pytest.raises(RuntimeError, match="exactly one backend worker"):
            await second.state.demo.claim_single_process()
    finally:
        await app.state.demo.release_single_process()
    await second.state.demo.claim_single_process()  # released on shutdown: a restarted process can claim it
    await second.state.demo.release_single_process()


async def test_runner_requests_pass_through_the_middleware_and_gateway_authentication(app, engine, monkeypatch):
    v = await start(app)
    try:
        session = await live(app)
        gateway = app.state.gateway
        seen = []
        original = gateway._authenticate

        async def spy(request, request_id):
            seen.append((request.url.path, request.headers.get("authorization", "")[:11], str(request_id)))
            return await original(request, request_id)
        monkeypatch.setattr(gateway, "_authenticate", spy)
        r = (await v.step("scout_inventory")).json()
        call = r["calls"][0]
        assert seen and seen[0][0] == "/gateway/merchanthub/inventory" and seen[0][1] == "Bearer wda_"
        assert seen[0][2] == call["request_id"]  # the request ID assigned by RequestContextMiddleware
        async with engine.connect() as conn:
            stored = (await conn.execute(text("select credential_id, decision, trace is not null from api_requests where id = :i"),
                                         {"i": call["request_id"]})).one()
        scout_credential = next(e["credential_id"] for e in session.credential_ids)
        assert str(stored[0]) == scout_credential and stored[1] == "ALLOW" and stored[2]
        app.state.demo.vault[session.id]["tokens"]["scout"] = "wda_" + "x" * 43  # a token the gateway does not know
        denied = (await v.step("scout_revenue")).json()
        assert denied["calls"][0]["status"] == 401 and denied["calls"][0]["gateway"] is None  # real authentication applies
    finally:
        await v.c.aclose()


async def test_a_real_client_disconnect_does_not_duplicate_execution(app, engine, hub, monkeypatch):
    """A real HTTP server and socket: the visitor's connection closes while the refund step is executing."""
    import socket
    import uvicorn
    v = await start(app)
    try:
        await run_until(v, "other_order")
        session = await live(app)
        original = app.state.demo.runner._call

        async def slow_refund(method, path, token, body=None, key=None):
            if path.endswith("/refund"):
                await asyncio.sleep(0.5)
            return await original(method, path, token, body, key)
        monkeypatch.setattr(app.state.demo.runner, "_call", slow_refund)
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, fd=None, log_level="warning", lifespan="off"))
        task = asyncio.create_task(server.serve(sockets=[sock]))
        while not server.started:
            await asyncio.sleep(0.02)
        try:
            cookie = v.c.cookies.get("warden_demo")
            raw = (f"POST /api/v1/demo/steps/refund_small HTTP/1.1\r\nHost: localhost\r\nOrigin: {ORIGIN}\r\n"
                   f"Cookie: warden_demo={cookie}\r\nX-CSRF-Token: {v.csrf}\r\nContent-Length: 0\r\n\r\n").encode()
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(raw)
            await writer.drain()
            await asyncio.sleep(0.25)  # the task is created and the refund call is in flight
            writer.close()  # the visitor's connection drops mid-step, before any response
            await writer.wait_closed()
            for _ in range(100):  # reconnect and read the recorded progress
                state = next(s["state"] for s in (await v.session())["steps"] if s["id"] == "refund_small")
                if state not in ("ready", "running"):
                    break
                await asyncio.sleep(0.1)
            assert state == "done"
            again = await v.step("refund_small")
            assert again.json()["replayed"] is True
        finally:
            server.should_exit = True
            await task
        assert await count(engine, "select count(*) from api_requests where delegation_id = :d and operation_id = 'orders.refund'",
                           d=session.delegation_id) == 1
        assert len(await hub.sql("select 1 from refunds where order_id = :o", o=session.fixtures["orders"]["own"])) == 1
    finally:
        await v.c.aclose()


@pytest.mark.parametrize("how", ["ended", "expired"])
async def test_consecutive_sessions_consent_expiry_and_suspension(app, engine, hub, how):
    first = await start(app)
    try:
        await run_until(first, "own_order")
        old = await live(app)
        old_view = await first.session()
        old_consent = old_view["consent_path"].rsplit("/", 1)[1]
        if how == "ended":
            assert (await first.post(f"{S}/end")).status_code == 204
        else:
            async with engine.begin() as conn:
                await conn.execute(text("update demo_sessions set expires_at = now() - interval '1 second' where id = :i"), {"i": old.id})
    finally:
        await first.c.aclose()
    second = await start(app)  # an expired session is found stale and cleaned up at this acquisition
    try:
        stored = await row(engine, old.id)
        assert stored.status == "ended" and stored.hub_cleanup_done
        assert [x[0] for x in await hub.sql("select status from customers where id = :c", c=old.fixtures["customers"]["own"])] == ["suspended"]
        login, _ = await customer_login(app, old_consent, old_view["customer"]["username"], old_view["customer"]["password"])
        assert login.status_code == 401  # the previous session's fictional customer can no longer sign in
        results = await run_until(second, "own_order")  # the next visitor's own consent works end to end
        new = await live(app)
        assert new.fixtures["customers"]["own"] != old.fixtures["customers"]["own"]
        assert gateway_calls(results["own_order"])[0]["status"] == 200
    finally:
        await second.c.aclose()


def bypass_consent_guard(monkeypatch):
    """Simulates a failure of the consent identity binding, to exercise the defenses behind it."""
    from app.demo import consent_guard

    async def allow(*args, **kwargs):
        return True
    monkeypatch.setattr(consent_guard, "subject_allowed", allow)
    monkeypatch.setattr(consent_guard, "approver_allowed", allow)


async def test_runner_revokes_a_foreign_delegation_even_if_the_consent_guard_were_bypassed(app, engine, hub, monkeypatch):
    """Defense in depth (found in the checkpoint 3 rehearsal): consent approved by a different customer account."""
    bypass_consent_guard(monkeypatch)
    v = await start(app)
    try:
        await run_until(v, "request_delegation")
        view = await v.session()
        consent_id = view["consent_path"].rsplit("/", 1)[1]
        login, customer = await customer_login(app, consent_id, "customer_001", hub.passwords["customer_001"])
        assert login.status_code == 200
        assert (await customer_approve(customer, consent_id)).status_code == 200
        r = await v.step("complete_delegation")
        assert r.status_code == 200 and r.json()["state"] == "failed" and "different customer" in r.json()["note"]
        session = await live(app)
        assert session.delegation_id is None and "delegated" not in app.state.demo.vault[session.id]
        async with engine.connect() as conn:
            d = (await conn.execute(text("select status from delegations where consent_session_id = :c"), {"c": consent_id})).one()
            audited = (await conn.execute(text("select count(*) from audit_events where event_type = 'demo.operator_action' "
                                               "and metadata->>'action' = 'foreign_delegation_revoked' "
                                               "and metadata->>'demo_session_id' = :s"), {"s": str(session.id)})).scalar_one()
        assert d.status == "revoked" and audited == 1
        assert (await v.step("own_order")).status_code == 409
    finally:
        await v.c.aclose()


async def test_cleanup_revokes_delegations_started_by_the_session_whoever_approved_them(app, engine, hub, monkeypatch):
    """Defense in depth: even if the guard were bypassed and the runner never saw the exchange, session end revokes it."""
    bypass_consent_guard(monkeypatch)
    v = await start(app)
    try:
        await run_until(v, "request_delegation")
        session = await live(app)
        tokens = app.state.demo.vault[session.id]["tokens"]
        consent_id = (await v.session())["consent_path"].rsplit("/", 1)[1]
        _, customer = await customer_login(app, consent_id, "customer_001", hub.passwords["customer_001"])
        assert (await customer_approve(customer, consent_id)).status_code == 200
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://localhost") as agent:  # outside the runner
            from tests.integration.gateway_support import bearer
            code = (await agent.get(f"/api/v1/agent/delegation-requests/{consent_id}", headers=bearer(tokens["assistant"]))).json()
            ex = await agent.post(f"/api/v1/agent/delegation-requests/{consent_id}/exchange", headers=bearer(tokens["assistant"]),
                                  json={"code": code["authorization_code"]})
            assert ex.status_code == 201
            assert (await v.post(f"{S}/end")).status_code == 204
            assert (await agent.get("/gateway/merchanthub/products", headers=bearer(ex.json()["token"]))).status_code == 401
        async with engine.connect() as conn:
            status = (await conn.execute(text("select status from delegations where id = :i"), {"i": ex.json()["delegation_id"]})).scalar_one()
        assert status == "revoked"
    finally:
        await v.c.aclose()



# ------------------------------------------------------------------ consent identity binding (pre-deployment review)
async def _consent_id(v: Visitor) -> str:
    return (await v.session())["consent_path"].rsplit("/", 1)[1]


async def test_another_customer_cannot_sign_in_to_a_demonstration_consent(app, engine, hub):
    v = await start(app)
    try:
        await run_until(v, "request_delegation")
        consent_id = await _consent_id(v)
        login, _ = await customer_login(app, consent_id, "customer_001", hub.passwords["customer_001"])  # valid credentials
        assert login.status_code == 401 and login.json()["error"]["code"] == "invalid_credentials"
        # another demonstration customer (fixtures of a different prefix, active, with a known password)
        other = await app.state.demo.hub.create_fixtures("d0ddba110", uuid.uuid4())
        login, _ = await customer_login(app, consent_id, other["customers"]["own"], other["own_customer_password"])
        assert login.status_code == 401
        async with engine.connect() as conn:
            sessions = (await conn.execute(text("select count(*) from customer_sessions where consent_session_id = :c"), {"c": consent_id})).scalar_one()
            consent = (await conn.execute(text("select status, external_user_id from consent_sessions where id = :c"), {"c": consent_id})).one()
            refused = (await conn.execute(text("select count(*) from audit_events where event_type = 'customer.login_failed' and target_id = :c "
                                               "and metadata->>'reason' = 'demo_customer_mismatch'"), {"c": consent_id})).scalar_one()
        assert sessions == 0 and tuple(consent) == ("pending", None) and refused == 2
        waiting = await v.step("complete_delegation")
        assert waiting.json()["state"] == "waiting_for_customer"  # nothing was approved
        await v.consent()  # the session's own fictional customer still can
        assert (await v.step("complete_delegation")).json()["state"] == "done"
    finally:
        await hub.sql("delete from orders where customer_id like 'd0ddba110%'")
        await hub.sql("delete from customers where id like 'd0ddba110%'")
        await v.c.aclose()


async def test_a_mismatched_customer_session_cannot_decide_a_demonstration_consent(app, engine):
    """Defense in depth behind sign-in: a customer session for another customer bound to this consent."""
    from app.delegation.customer_auth import create_customer_session
    from app.delegation.models import ExternalUser
    from app.identity.tokens import customer_csrf_token_for
    v = await start(app)
    try:
        await run_until(v, "request_delegation")
        consent_id = await _consent_id(v)
        session = await live(app)
        async with app.state.session_factory() as s, s.begin():
            user = await s.scalar(select(ExternalUser).where(ExternalUser.organization_id == session.organization_id,
                                                             ExternalUser.subject == "customer_001"))
            if user is None:
                user = ExternalUser(organization_id=session.organization_id, issuer="merchanthub-demo", subject="customer_001")
                s.add(user)
                await s.flush()
            token, _ = await create_customer_session(s, organization_id=session.organization_id, external_user_id=user.id,
                                                     consent_session_id=uuid.UUID(consent_id), not_after=None)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://localhost", headers={"Origin": ORIGIN},
                               cookies={"warden_customer_session": token}) as forged:
            scope = (await forged.get(f"/api/v1/customer/consents/{consent_id}")).json()["scope_hash"]
            for verb in ("approve", "reject"):
                r = await forged.post(f"/api/v1/customer/consents/{consent_id}/{verb}", json={"scope_hash": scope},
                                      headers={"X-CSRF-Token": customer_csrf_token_for(token)})
                assert r.status_code == 409, (verb, r.text)
        async with engine.connect() as conn:
            assert (await conn.execute(text("select status from consent_sessions where id = :c"), {"c": consent_id})).scalar_one() == "pending"
            assert (await conn.execute(text("select count(*) from delegations where consent_session_id = :c"), {"c": consent_id})).scalar_one() == 0
    finally:
        await v.c.aclose()


async def test_no_code_or_credential_for_a_consent_decided_by_the_wrong_customer(app, engine, hub, monkeypatch):
    """If a wrong-customer approval ever existed (for example from before this check), the agent gets nothing."""
    from tests.integration.gateway_support import bearer
    v = await start(app)
    try:
        await run_until(v, "request_delegation")
        consent_id = await _consent_id(v)
        session = await live(app)
        token = app.state.demo.vault[session.id]["tokens"]["assistant"]
        with monkeypatch.context() as m:
            bypass_consent_guard(m)
            _, customer = await customer_login(app, consent_id, "customer_001", hub.passwords["customer_001"])
            assert (await customer_approve(customer, consent_id)).status_code == 200
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://localhost") as agent:
            pickup = await agent.get(f"/api/v1/agent/delegation-requests/{consent_id}", headers=bearer(token))
            assert pickup.status_code == 400 and pickup.json()["error"]["code"] == "invalid_grant" and "wdc_" not in pickup.text
            ex = await agent.post(f"/api/v1/agent/delegation-requests/{consent_id}/exchange", headers=bearer(token),
                                  json={"code": "wdc_" + "x" * 43})
            assert ex.status_code == 400 and "token" not in ex.json()
        async with engine.connect() as conn:
            consent = (await conn.execute(text("select code_hash from consent_sessions where id = :c"), {"c": consent_id})).one()
            delegated = (await conn.execute(text("select count(*) from credentials c join delegations d on d.id = c.delegation_id "
                                                 "where d.consent_session_id = :c"), {"c": consent_id})).scalar_one()
            issued = (await conn.execute(text("select count(*) from audit_events where event_type = 'delegation.code_issued' "
                                              "and target_id = :c"), {"c": consent_id})).scalar_one()
        assert consent.code_hash is None and delegated == 0 and issued == 0  # the minted code was rolled back
        assert (await v.step("complete_delegation")).json()["state"] == "failed"
    finally:
        await v.c.aclose()


async def test_consent_outside_the_demonstration_is_unchanged_with_the_demo_enabled(app, engine, hub):
    """A bootstrap credential that no demonstration session issued: any entitled customer may consent, as before."""
    from app.audit.service import AuditContext
    from app.identity.schemas import CredentialCreate
    from tests.integration.gateway_support import bearer
    async with app.state.session_factory() as s, s.begin():
        operator = await app.state.demo._operator(s)
        agents = await app.state.demo._agent_ids(s, operator)
        _, token = await app.state.demo._agents(s, operator).issue_credential(
            agents["assistant"], CredentialCreate(label="non-demo", ttl_seconds=600), AuditContext("system"))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://localhost") as agent:
        req = (await agent.post("/api/v1/agent/delegation-requests", headers=bearer(token), json={
            "service_slug": "merchanthub", "operations": ["orders.read"], "limits": {}, "ttl_seconds": 600})).json()
        login, customer = await customer_login(app, req["id"], "customer_001", hub.passwords["customer_001"])
        assert login.status_code == 200
        assert (await customer_approve(customer, req["id"])).status_code == 200
        code = (await agent.get(f"/api/v1/agent/delegation-requests/{req['id']}", headers=bearer(token))).json()["authorization_code"]
        ex = await agent.post(f"/api/v1/agent/delegation-requests/{req['id']}/exchange", headers=bearer(token), json={"code": code})
        assert ex.status_code == 201
        assert (await agent.get("/gateway/merchanthub/orders/1042", headers=bearer(ex.json()["token"]))).status_code == 200
