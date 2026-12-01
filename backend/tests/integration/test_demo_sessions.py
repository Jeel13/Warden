"""Specification 10, checkpoint 1: registry protection and the exclusive demonstration session (real Warden, real
isolated MerchantHub). Visitors are never administrators; cleanup revokes everything a session could have used."""
import asyncio
import uuid
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text, update
from app.core.database import create_session_factory
from app.delegation.demo_seed import seed_endpoint_controls
from app.demo import sessions as sessions_module
from app.demo.accesscode import hash_code
from app.demo.models import DemoControl, DemoSession
from app.demo.sessions import DemoService
from app.identity.models import Administrator
from app.main import create_app
from app.organizations.models import Organization
from app.organizations.seed import DEMO_ORG_SLUG, seed_demo_organization
from app.policies.demo_seed import seed_demo_policies
from app.services.demo_seed import seed_merchanthub
from app.services.models import Endpoint, Service
from app.services.registry import RegistryError, RegistryService
from app.services.schemas import EndpointUpdate, ResourceContext
from tests.integration.conftest import ORIGIN
from tests.integration.delegation_support import approve as customer_approve, customer_login
from tests.integration.gateway_support import bearer

pytestmark = pytest.mark.integration
from tests.integration.demo_support import CODE, S, acquire, app, client, demo_settings, live, row  # noqa: E402,F401  (fixtures)


# ------------------------------------------------------------------ registry protection (all organizations)
@pytest.fixture
async def registry_tenant(app, make_tenant, demo_settings):
    tenant = await make_tenant()
    r = await tenant.post("/api/v1/services", {"name": "Hub", "slug": "hub", "upstream_base_url": demo_settings.merchanthub_base_url,
                                               "auth_config": {"type": "bearer", "secret_ref": "env:MERCHANTHUB_SERVICE_CREDENTIAL"}})
    assert r.status_code == 201, r.text
    return tenant, r.json()["id"]


@pytest.mark.parametrize("template", ["/internal/identity/assertions", "/Internal/context/orders/{order_id}", "/{x}/identity/assertions",
                                      "/internal", "/{p}/{q}"])
async def test_registry_refuses_internal_destinations(registry_tenant, template):
    tenant, sid = registry_tenant
    r = await tenant.post(f"/api/v1/services/{sid}/endpoints", {"operation_id": "probe.op", "method": "POST", "path_template": template,
                                                                 "risk_level": "high"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_destination", (template, r.text)


async def test_registry_refuses_context_paths_outside_internal_context(registry_tenant):
    tenant, sid = registry_tenant
    bad = {"resource_type": "order", "id_param": "order_id", "context_path": "/orders/{order_id}"}
    r = await tenant.post(f"/api/v1/services/{sid}/endpoints", {"operation_id": "probe.ctx", "method": "GET",
                                                                 "path_template": "/probe/{order_id}", "risk_level": "low",
                                                                 "resource_context": bad})
    assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_destination"
    ok = await tenant.post(f"/api/v1/services/{sid}/endpoints", {"operation_id": "probe.ok", "method": "GET",
                                                                  "path_template": "/probe/{order_id}", "risk_level": "low"})
    assert ok.status_code == 201
    upd = await tenant.patch(f"/api/v1/services/{sid}/endpoints/{ok.json()['id']}", {"resource_context": {
        "resource_type": "order", "id_param": "order_id", "context_path": "/internal/identity/{order_id}"}})
    assert upd.status_code == 422 and upd.json()["error"]["code"] == "validation_error"  # not editable over the API at all


async def test_registry_update_path_refuses_internal_context(app, engine, demo_settings):
    """The service-layer update (used by seeding) applies the same destination rule as creation."""
    factory = create_session_factory(engine)
    async with factory() as s:
        org = await s.scalar(select(Organization.id).where(Organization.slug == DEMO_ORG_SLUG))
        reg = RegistryService(s, org, demo_settings.merchanthub_base_url)
        svc = await s.scalar(select(Service).where(Service.organization_id == org))
        ep = await s.scalar(select(Endpoint).where(Endpoint.service_id == svc.id, Endpoint.path_template.contains("{order_id}")))
        param = "order_id"
        with pytest.raises(RegistryError) as bad:
            await reg.update_endpoint(svc.id, ep.id, EndpointUpdate(resource_context=ResourceContext(
                resource_type="order", id_param=param, context_path="/internal/identity/{order_id}")))
        assert bad.value.code == "invalid_destination"
        updated = await reg.update_endpoint(svc.id, ep.id, EndpointUpdate(resource_context=ResourceContext(
            resource_type="order", id_param=param, context_path="/internal/context/orders/{order_id}")))
        assert updated.resource_context["context_path"] == "/internal/context/orders/{order_id}"
        await s.rollback()  # leave the seeded registry untouched


# ------------------------------------------------------------------ acquisition
async def test_acquire_issues_fresh_fixtures_and_a_visitor_cookie(app, engine, hub):
    async with client(app) as c:
        r = await acquire(c)
        assert r.status_code == 201, r.text
        body = r.json()
        assert body["status"] == "active" and body["customer"]["username"].endswith("_c1") and len(body["customer"]["password"]) == 16
        assert "warden_demo" in r.headers["set-cookie"] and "HttpOnly" in r.headers["set-cookie"] and "SameSite=strict" in r.headers["set-cookie"]
        assert r.headers["cache-control"] == "no-store"
        assert "wda_" not in r.text and "wdv_" not in r.text  # agent tokens and the cookie token are never in a body
        again = await c.get(S)
        assert again.status_code == 200 and again.json()["customer"] == body["customer"] and again.json()["csrf_token"] == body["csrf_token"]
    session = await live(app)
    assert session.status == "active" and len(session.credential_ids) == 2
    prefix = session.fixture_prefix
    customers = await hub.sql("select id, status from customers where id like :p order by id", p=f"{prefix}%")
    assert [tuple(x) for x in customers] == [(f"{prefix}_c1", "active"), (f"{prefix}_c2", "active")]
    async with engine.connect() as conn:
        stored = (await conn.execute(text("select row_to_json(d)::text from demo_sessions d where id = :i"), {"i": session.id})).scalar_one()
    assert "wda_" not in stored and "wdv_" not in stored and body["customer"]["password"] not in stored


async def test_wrong_codes_missing_origin_and_cooldown(app, monkeypatch):
    async with client(app) as c:
        assert (await acquire(c, "wrong-code-123")).status_code == 401
        no_origin = await c.post(S, json={"access_code": CODE}, headers={"Origin": "https://evil.example"})
        assert no_origin.status_code == 403
        monkeypatch.setattr(sessions_module, "FAILURES_LIMIT", 3)
        for _ in range(3):
            await acquire(c, "wrong-code-123")
        limited = await acquire(c)  # even the right code waits during the cooldown
        assert limited.status_code == 429 and "retry-after" in limited.headers
    assert await live(app) is None


async def test_a_second_visitor_is_told_the_slot_is_busy(app):
    async with client(app) as first, client(app) as second:
        assert (await acquire(first)).status_code == 201
        busy = await acquire(second)
        assert busy.status_code == 409 and busy.json()["error"]["code"] == "demo_busy"
        assert 1 <= busy.json()["error"]["retry_after_seconds"] <= 1800
        avail = (await second.get("/api/v1/demo/availability")).json()
        assert avail["available"] is False and avail["retry_after_seconds"] > 0
        assert (await second.get(S)).status_code == 401  # no cookie, no session


async def test_concurrent_acquisition_yields_exactly_one_session(app):
    clients = [client(app) for _ in range(6)]
    try:
        results = await asyncio.gather(*(acquire(c) for c in clients))
    finally:
        for c in clients:
            await c.aclose()
    codes = sorted(r.status_code for r in results)
    assert codes == [201] + [409] * 5, [r.text for r in results]
    async with app.state.session_factory() as s:
        assert len((await s.scalars(select(DemoSession).where(DemoSession.status.in_(("provisioning", "active"))))).all()) == 1


# ------------------------------------------------------------------ visitors are not administrators, agents or customers
async def test_the_visitor_cookie_opens_nothing_else(app):
    async with client(app) as c:
        assert (await acquire(c)).status_code == 201
        for path in ("/api/v1/agents", "/api/v1/approvals", "/api/v1/dashboard/summary", "/api/v1/gateway-requests",
                     "/api/v1/audit-events", "/api/v1/auth/me", "/api/v1/customer/session", "/api/v1/customer/delegations"):
            assert (await c.get(path)).status_code == 401, path
        assert (await c.get("/gateway/merchanthub/products")).status_code == 401
        assert (await c.post("/api/v1/policies", json={})).status_code in (401, 403)


async def test_the_demo_operator_can_never_sign_in(app, engine):
    async with client(app) as c:
        for password in ("!no-login", "", "x" * 20):
            r = await c.post("/api/v1/auth/login", json={"username": "demo-operator", "password": password or "a"})
            assert r.status_code == 401
    from app.identity.admin_auth import create_session
    async with create_session_factory(engine)() as s, s.begin():  # even a forged session row is ignored for a disabled account
        operator = await s.scalar(select(Administrator).where(Administrator.username == "demo-operator"))
        token, _ = await create_session(s, operator)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://localhost", cookies={"warden_session": token}) as c:
        assert (await c.get("/api/v1/auth/me")).status_code == 401


# ------------------------------------------------------------------ ending, expiry and cleanup
async def _drive_to_pending_approval(app, c, hub):
    """Uses the session's own in-memory agent credentials through the real flows: consent, task, a 7500 refund."""
    session = await live(app)
    tokens = app.state.demo.vault[session.id]["tokens"]
    password = app.state.demo.vault[session.id]["customer_password"]
    customer, own_order = session.fixtures["customers"]["own"], session.fixtures["orders"]["own"]
    async with AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://localhost") as agent:
        req = (await agent.post("/api/v1/agent/delegation-requests", headers=bearer(tokens["assistant"]), json={
            "service_slug": "merchanthub", "operations": ["orders.read", "orders.refund"],
            "limits": {"budget_cents": 20000, "max_amount_cents": 20000}, "ttl_seconds": 3600})).json()
        _, cust = await customer_login(app, req["id"], customer, password)
        assert (await customer_approve(cust, req["id"])).status_code == 200
        code = (await agent.get(f"/api/v1/agent/delegation-requests/{req['id']}", headers=bearer(tokens["assistant"]))).json()["authorization_code"]
        delegated = (await agent.post(f"/api/v1/agent/delegation-requests/{req['id']}/exchange", headers=bearer(tokens["assistant"]),
                                      json={"code": code})).json()
        task = (await agent.post("/api/v1/agent/task-grants", headers=bearer(delegated["token"]), json={
            "operations": ["orders.refund"], "resource_constraints": {"order": [str(own_order)]},
            "limits": {"budget_cents": 10000, "max_amount_cents": 10000}, "max_budget_operations": 1})).json()
        r = await agent.post(f"/gateway/merchanthub/orders/{own_order}/refund", headers={**bearer(task["token"]), "Idempotency-Key": "k-" + uuid.uuid4().hex},
                             json={"amount_cents": 7500, "currency": "USD"})
        assert r.status_code == 202, r.text
    return session, tokens, delegated, task, r.json()["approval_id"]


async def test_ending_a_session_revokes_everything_and_frees_the_slot(app, engine, hub):
    async with client(app) as c:
        acquired = await acquire(c)
        session, tokens, delegated, task, approval_id = await _drive_to_pending_approval(app, c, hub)
        assert (await c.post(f"{S}/end")).status_code == 403  # CSRF is required
        ended = await c.post(f"{S}/end", headers={"X-CSRF-Token": acquired.json()["csrf_token"]})
        assert ended.status_code == 204
        assert (await c.get(S)).status_code == 401
    r = await row(engine, session.id)
    assert r.status == "ended" and r.token_hash is None
    assert r.warden_cleanup_done and r.hub_cleanup_done and r.end_reason == "visitor_ended"
    async with AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://localhost") as agent:
        for token in (tokens["scout"], tokens["assistant"], delegated["token"], task["token"]):
            assert (await agent.get("/gateway/merchanthub/products", headers=bearer(token))).status_code == 401
    async with engine.connect() as conn:
        a = (await conn.execute(text("select status, decision_note, decided_by from approvals where id = :i"), {"i": approval_id})).one()
        operator = (await conn.execute(text("select id from administrators where username = 'demo-operator'"))).scalar_one()
        actions = [tuple(x) for x in await conn.execute(text(
            "select metadata->>'action', metadata->>'demo_session_id' from audit_events where event_type = 'demo.operator_action' "
            "and target_id = :s order by created_at, metadata->>'action'"), {"s": session.id})]
        delegation = (await conn.execute(text("select status from delegations where id = :i"), {"i": delegated["delegation_id"]})).scalar_one()
    assert tuple(a) == ("rejected", "demo session ended", operator)
    assert delegation == "revoked"
    assert {x[0] for x in actions} == {"credential_revoked", "delegation_revoked", "approval_rejected"}
    assert all(x[1] == str(session.id) for x in actions)  # every operator action names the responsible session
    customers = await hub.sql("select status from customers where id like :p", p=f"{session.fixture_prefix}%")
    assert {x[0] for x in customers} == {"suspended"}
    async with client(app) as other:
        assert (await acquire(other)).status_code == 201  # the slot is free again


@pytest.mark.parametrize("column", ["expires_at", "last_seen_at"])
async def test_absolute_and_idle_expiry_end_the_session(app, engine, column):
    async with client(app) as c:
        assert (await acquire(c)).status_code == 201
        session = await live(app)
        async with engine.begin() as conn:
            await conn.execute(text(f"update demo_sessions set {column} = now() - interval '1 hour', "
                                    "created_at = now() - interval '2 hours' where id = :i"), {"i": session.id})
        assert (await c.get(S)).status_code == 401
    r = await row(engine, session.id)
    assert r.status == "ended" and r.end_reason == ("expired" if column == "expires_at" else "idle")
    assert session.id not in app.state.demo.vault


async def test_a_crashed_session_is_recovered_at_startup_and_cannot_regain_authority(app, engine, demo_settings):
    async with client(app) as c:
        acquired = await acquire(c)
        session = await live(app)
        tokens = dict(app.state.demo.vault[session.id]["tokens"])
        restarted = create_app(demo_settings, engine)  # a new process: new epoch, empty vault
        await restarted.state.demo.recover()
        r = await row(engine, session.id)
        assert r.status == "ended" and r.end_reason == "interrupted" and r.warden_cleanup_done
        async with AsyncClient(transport=ASGITransport(app=restarted, raise_app_exceptions=False), base_url="http://localhost",
                               headers={"Origin": ORIGIN}, cookies=c.cookies) as same_cookie:
            assert (await same_cookie.get(S)).status_code == 401  # the old cookie never works again
            for token in tokens.values():
                assert (await same_cookie.get("/gateway/merchanthub/products", headers=bearer(token))).status_code == 401
        assert acquired.status_code == 201
        async with client(restarted) as other:
            assert (await acquire(other)).status_code == 201


async def test_a_stale_session_is_taken_over_without_a_restart_hook(app, engine, demo_settings):
    async with client(app) as c:
        assert (await acquire(c)).status_code == 201
        stale = await live(app)
    other_process = create_app(demo_settings, engine)  # its vault does not know the live session: stale for it
    async with client(other_process) as c2:
        assert (await acquire(c2)).status_code == 201
    r = await row(engine, stale.id)
    assert r.status == "ended" and r.end_reason == "interrupted"


async def test_hub_cleanup_is_resumable(app, engine, monkeypatch):
    async with client(app) as c:
        acquired = await acquire(c)
        session = await live(app)
        original = app.state.demo.hub.suspend_fixtures
        async def down(*a, **k):
            from app.demo.hub import HubUnavailable
            raise HubUnavailable
        monkeypatch.setattr(app.state.demo.hub, "suspend_fixtures", down)
        assert (await c.post(f"{S}/end", headers={"X-CSRF-Token": acquired.json()["csrf_token"]})).status_code == 204
    r = await row(engine, session.id)
    assert r.status == "ending" and r.warden_cleanup_done and not r.hub_cleanup_done
    monkeypatch.setattr(app.state.demo.hub, "suspend_fixtures", original)
    async with client(app) as c2:
        assert (await acquire(c2)).status_code == 201  # the next acquisition finishes the pending cleanup first
    r = await row(engine, session.id)
    assert r.status == "ended" and r.hub_cleanup_done


async def test_owner_force_end(app, engine):
    async with client(app) as c:
        assert (await acquire(c)).status_code == 201
        session = await live(app)
        ended = await app.state.demo.force_end(None)
        assert ended == session.id and (await c.get(S)).status_code == 401
    r = await row(engine, session.id)
    assert r.status == "ended" and r.end_reason == "owner_force_end"


async def test_a_failed_provisioning_leaves_no_session_and_no_credentials(app, engine, monkeypatch):
    async def broken(*a, **k):
        from app.demo.hub import HubUnavailable
        raise HubUnavailable
    monkeypatch.setattr(app.state.demo.hub, "create_fixtures", broken)
    async with client(app) as c:
        r = await acquire(c)
        assert r.status_code == 503 and r.json()["error"]["code"] == "demo_unavailable"
    assert await live(app) is None
    async with engine.connect() as conn:
        failed = (await conn.execute(text("select status, credential_ids from demo_sessions order by created_at desc limit 1"))).one()
    assert failed.status == "failed" and failed.credential_ids == []


async def test_access_code_is_stored_only_as_scrypt():
    from app.demo.accesscode import verify_code
    h = hash_code(CODE)
    assert h.startswith("scrypt$") and CODE not in h and verify_code(h, CODE) and not verify_code(h, CODE + "x")
    assert not verify_code(None, CODE) and not verify_code("garbage", CODE)
    with pytest.raises(ValueError):
        hash_code("short")
