"""Gateway enforcement through the real application, PostgreSQL and an instrumented upstream."""

import logging
import uuid
from dataclasses import dataclass

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from app.main import create_app
from tests.integration.gateway_support import UpstreamDouble, bearer, build_gateway_world, error_of

pytestmark = pytest.mark.integration
G = "/gateway/merchanthub"
REFUND = {"amount_cents": 2500, "currency": "USD"}


@dataclass
class GW:
    app: object
    client: AsyncClient
    double: UpstreamDouble


@pytest.fixture
async def double():
    return UpstreamDouble()


@pytest.fixture
async def gw(settings, engine, migrated_database, double):
    app = create_app(settings, engine, upstream_transport=double.transport())
    async with AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://localhost") as c:
        yield GW(app, c, double)


@pytest.fixture
async def gworld(make_tenant, settings):
    return await build_gateway_world(await make_tenant(), settings)


async def call(gw, world, who, method, path, headers=None, **kw):
    return await gw.client.request(method, G + path, headers={**bearer(world.tokens[who]), **(headers or {})}, **kw)


async def requests_for(engine, world):
    async with engine.connect() as c:
        return (await c.execute(text("select * from api_requests where organization_id = :o order by created_at, id"), {"o": world.tenant.org_id})).all()


async def events_for(engine, world, prefix="gateway."):
    async with engine.connect() as c:
        return (await c.execute(text("select event_type, actor_type, actor_id, metadata, details from audit_events "
                                     "where organization_id = :o and event_type like :p order by created_at, id"),
                                {"o": world.tenant.org_id, "p": prefix + "%"})).all()


# ------------------------------------------------------------------ authentication
async def test_credentials_are_required_and_failures_are_indistinguishable(gw, gworld, engine, caplog):
    t = gworld.tenant
    token = gworld.tokens["scout"]
    expired = await t.post(f"/api/v1/agents/{gworld.agents['ops']['id']}/credentials", {"ttl_seconds": 60})
    async with engine.begin() as c:
        await c.execute(text("update credentials set created_at = now() - interval '2 hours', expires_at = now() - interval '1 hour' where id = :i"),
                        {"i": uuid.UUID(expired.json()["id"])})
    revoked_cred = gworld.credentials["picky"]
    await t.post(f"/api/v1/agents/{gworld.agents['picky']['id']}/credentials/{revoked_cred['id']}/revoke")
    suspended = gworld.credentials["ops"]
    await t.post(f"/api/v1/agents/{gworld.agents['ops']['id']}/suspend")
    attempts = {
        "none": {},
        "wrong scheme": {"Authorization": f"Basic {token}"},
        "empty": {"Authorization": "Bearer "},
        "garbage": {"Authorization": "Bearer not-a-token"},
        "unknown": {"Authorization": "Bearer wda_" + "A" * 43},
        "expired": bearer(expired.json()["token"]),
        "revoked credential": bearer(revoked_cred["token"]),
        "suspended agent": bearer(suspended["token"]),
        "admin session token": bearer(t.client.cookies.get("warden_session")),
        "two headers": None,
    }
    with caplog.at_level(logging.WARNING, logger="warden.security"):
        responses = {}
        for name, headers in attempts.items():
            if headers is None:
                r = await gw.client.get(G + "/products", headers=[("Authorization", f"Bearer {token}"), ("Authorization", f"Bearer {token}")])
            else:
                r = await gw.client.get(G + "/products", headers=headers)
            responses[name] = r
    for name, r in responses.items():
        assert r.status_code == 401, name
        assert error_of(r)["code"] == "invalid_credential" and r.headers["www-authenticate"] == "Bearer", name
        assert set(error_of(r)) == {"code", "message", "request_id"}
    assert len({error_of(r)["message"] for r in responses.values()}) == 1
    assert gw.double.calls == []
    assert await requests_for(engine, gworld) == []  # unauthenticated requests are never attributed to an organization
    log = caplog.text
    assert "gateway.auth_failed" in log and {"expired", "revoked", "agent_inactive", "unknown", "malformed"} <= set(
        r.reason for r in caplog.records if hasattr(r, "reason"))
    for secret in (token, expired.json()["token"], revoked_cred["token"], t.client.cookies.get("warden_session")):
        assert secret not in log


async def test_an_administrator_session_cannot_use_the_gateway(gw, gworld, new_client):
    cookie = gworld.tenant.client.cookies.get("warden_session")
    gw.client.cookies.set("warden_session", cookie)
    r = await gw.client.get(G + "/products", headers={"X-CSRF-Token": gworld.tenant.csrf})
    assert r.status_code == 401 and gw.double.calls == []
    # and an agent credential cannot reach the administrator API
    assert (await new_client().get("/api/v1/agents", headers=bearer(gworld.tokens["scout"]))).status_code == 401


async def test_immediate_effect_of_revocation_and_suspension(gw, gworld):
    t = gworld.tenant
    assert (await call(gw, gworld, "scout", "GET", "/products")).status_code == 200
    assert (await call(gw, gworld, "scout", "GET", "/products")).status_code == 200
    await t.post(f"/api/v1/agents/{gworld.agents['scout']['id']}/credentials/{gworld.credentials['scout']['id']}/revoke")
    assert (await call(gw, gworld, "scout", "GET", "/products")).status_code == 401
    before = len(gw.double.calls)
    assert (await call(gw, gworld, "ops", "GET", "/products")).status_code == 200
    await t.post(f"/api/v1/agents/{gworld.agents['ops']['id']}/suspend")
    assert (await call(gw, gworld, "ops", "GET", "/products")).status_code == 401
    await t.post(f"/api/v1/agents/{gworld.agents['ops']['id']}/reactivate")
    assert (await call(gw, gworld, "ops", "GET", "/products")).status_code == 200
    await t.post(f"/api/v1/agents/{gworld.agents['ops']['id']}/revoke")
    assert (await call(gw, gworld, "ops", "GET", "/products")).status_code == 401
    assert len(gw.double.calls) == before + 2  # only the two allowed calls reached the upstream


# ------------------------------------------------------------------ durable records for ALLOW
async def test_allow_leaves_a_complete_durable_record(gw, gworld, engine):
    r = await call(gw, gworld, "scout", "GET", "/products")
    assert r.status_code == 200 and r.json()["path"] == "/products"
    (row,) = await requests_for(engine, gworld)
    assert str(row.id) == r.headers["x-request-id"] and row.organization_id == gworld.tenant.org_id
    assert str(row.agent_id) == gworld.agents["scout"]["id"] and str(row.credential_id) == gworld.credentials["scout"]["id"]
    assert str(row.service_id) == gworld.service_id and row.operation_id == "products.read" and row.http_method == "GET"
    assert (row.decision, row.reason_code, row.execution_status, row.upstream_status) == ("ALLOW", "allowed", "confirmed_response", 200)
    assert row.evidence and row.evidence[0]["rule_id"] == "allow-always" and row.evidence[0]["policy_version"] == 1
    assert row.latency_ms >= 0 and row.completed_at is not None and row.created_at <= row.completed_at
    types = [e.event_type for e in await events_for(engine, gworld)]
    assert types == ["gateway.decision", "gateway.executed"]
    assert all(e.actor_type == "agent" and str(e.actor_id) == gworld.agents["scout"]["id"] for e in await events_for(engine, gworld))
    assert "matched" not in r.text and gworld.policies["inventory-scout-read"]["id"] not in r.text


async def test_response_headers_are_limited(gw, gworld):
    r = await call(gw, gworld, "scout", "GET", "/products")
    assert set(r.headers) <= {"content-type", "content-length", "x-request-id"}
    assert r.headers["content-type"].startswith("application/json")


# ------------------------------------------------------------------ resolution
async def test_resolution_is_organization_scoped_and_uniform(gw, gworld, engine, make_tenant, settings):
    t = gworld.tenant
    other = await build_gateway_world(await make_tenant(), settings)
    ep = next(e for e in (await t.client.get(f"/api/v1/services/{gworld.service_id}/endpoints")).json() if e["operation_id"] == "reports.read")
    await t.patch(f"/api/v1/services/{gworld.service_id}/endpoints/{ep['id']}", {"enabled": False})
    missing = await call(gw, gworld, "scout", "GET", "/nothing/here")
    disabled_endpoint = await call(gw, gworld, "scout", "GET", "/reports/revenue")
    unknown_service = await gw.client.get("/gateway/nosuchservice/products", headers=bearer(gworld.tokens["scout"]))
    await t.patch(f"/api/v1/services/{gworld.service_id}", {"enabled": False})
    disabled_service = await call(gw, gworld, "scout", "GET", "/products")
    for r in (missing, disabled_endpoint, unknown_service, disabled_service):
        assert r.status_code == 404 and error_of(r)["code"] == "not_found" and set(error_of(r)) == {"code", "message", "request_id"}
    assert len({error_of(r)["message"] for r in (missing, disabled_endpoint, unknown_service, disabled_service)}) == 1
    reasons = [row.reason_code for row in await requests_for(engine, gworld)]
    assert reasons == ["operation_not_found", "endpoint_disabled", "service_not_found", "service_disabled"]  # precise internally
    assert gw.double.calls == []
    # another organization's agent never sees this organization's service
    r = await gw.client.get(G + "/products", headers=bearer(other.tokens["scout"]))
    assert r.status_code == 200  # its own `merchanthub` service
    assert gw.double.business_calls[-1].path == "/products"
    t.client.headers.pop("Origin", None)


async def test_unsupported_methods(gw, gworld, engine):
    for method, path in (("POST", "/products"), ("DELETE", "/products"), ("PUT", "/orders/1042"), ("PATCH", "/orders/1042/refund"), ("GET", "/orders/1042/refund")):
        r = await call(gw, gworld, "ops", method, path)
        assert r.status_code == 405 and error_of(r)["code"] == "method_not_allowed", (method, path)
    for method in ("HEAD", "OPTIONS", "TRACE"):
        assert (await gw.client.request(method, G + "/products", headers=bearer(gworld.tokens["ops"]))).status_code in (404, 405)
    assert gw.double.calls == []
    assert {r.reason_code for r in await requests_for(engine, gworld)} == {"method_not_allowed"}


# ------------------------------------------------------------------ request validation
async def test_query_parameters_are_not_supported(gw, gworld, engine):
    for q in (b"limit=5", b"a=1&a=2", b"x", b"order_id=1043", b"%00"):
        r = await gw.client.get(G + "/products?" + q.decode(), headers=bearer(gworld.tokens["scout"]))
        assert r.status_code == 422 and error_of(r)["code"] == "invalid_query", q
    r = await call(gw, gworld, "scout", "GET", "/products", params={"limit": 5})
    assert r.status_code == 422 and error_of(r)["code"] == "invalid_query"
    assert gw.double.calls == []
    assert {row.reason_code for row in await requests_for(engine, gworld)} == {"query_not_supported"}


async def test_bodies_are_rejected_where_no_schema_exists(gw, gworld):
    r = await call(gw, gworld, "scout", "GET", "/products", content=b'{"a":1}', headers={"Content-Type": "application/json"})
    assert r.status_code == 422 and error_of(r)["code"] == "invalid_request"
    assert gw.double.calls == []
    r = await call(gw, gworld, "ops", "DELETE", "/orders/1042", content=b"x", headers={"Content-Type": "text/plain"})
    assert r.status_code == 422 and gw.double.business_calls == []


@pytest.mark.parametrize(
    "content,headers,status,code",
    [
        (b'{"amount_cents": 2500, "currency": "USD"}', {}, 415, "unsupported_media_type"),
        (b'{"amount_cents": 2500, "currency": "USD"}', {"Content-Type": "text/plain"}, 415, "unsupported_media_type"),
        (b'{"amount_cents": 2500, "currency": "USD"}', {"Content-Type": "application/json; boundary=x"}, 415, "unsupported_media_type"),
        (b'{"amount_cents": 2500, "currency": "USD"}', {"Content-Type": "application/jsonx"}, 415, "unsupported_media_type"),
        (b'{"amount_cents": 25, "currency": "USD", "pad": "' + b"x" * 9000 + b'"}', {"Content-Type": "application/json"}, 413, "payload_too_large"),
        (b"", {"Content-Type": "application/json"}, 422, "invalid_request"),
        (b"{", {"Content-Type": "application/json"}, 422, "invalid_request"),
        (b"[]", {"Content-Type": "application/json"}, 422, "invalid_request"),
        (b'{"amount_cents": 1, "amount_cents": 2, "currency": "USD"}', {"Content-Type": "application/json"}, 422, "invalid_request"),
        (b'{"amount_cents": NaN, "currency": "USD"}', {"Content-Type": "application/json"}, 422, "invalid_request"),
        (b'{"amount_cents": 25.0, "currency": "USD"}', {"Content-Type": "application/json"}, 422, "invalid_request"),
        (b'{"amount_cents": "25", "currency": "USD"}', {"Content-Type": "application/json"}, 422, "invalid_request"),
        (b'{"amount_cents": true, "currency": "USD"}', {"Content-Type": "application/json"}, 422, "invalid_request"),
        (b'{"amount_cents": 0, "currency": "USD"}', {"Content-Type": "application/json"}, 422, "invalid_request"),
        (b'{"amount_cents": 25}', {"Content-Type": "application/json"}, 422, "invalid_request"),
        (b'{"amount_cents": 25, "currency": "EUR"}', {"Content-Type": "application/json"}, 422, "invalid_request"),
        (b'{"amount_cents": 25, "currency": "USD", "customer_id": "customer_002"}', {"Content-Type": "application/json"}, 422, "invalid_request"),
        (b'\xff\xfe', {"Content-Type": "application/json"}, 422, "invalid_request"),
    ],
)
async def test_request_body_validation_happens_before_authorization_and_upstream(gw, gworld, content, headers, status, code):
    r = await call(gw, gworld, "ops", "POST", "/orders/1042/refund", content=content, headers=headers)
    assert r.status_code == status and error_of(r)["code"] == code
    assert gw.double.calls == []
    assert "customer_002" not in r.text


async def test_duplicate_content_type_headers_are_rejected(gw, gworld):
    r = await gw.client.post(G + "/orders/1042/refund", content=b'{"amount_cents": 25, "currency": "USD"}',
                             headers=[("Authorization", f"Bearer {gworld.tokens['ops']}"), ("Content-Type", "application/json"), ("Content-Type", "application/json")])
    assert r.status_code == 415 and gw.double.calls == []


async def test_charset_parameter_is_accepted_and_the_validated_body_is_what_is_sent(gw, gworld):
    r = await call(gw, gworld, "ops", "POST", "/orders/1042/refund", content=b'{ "currency" : "USD",\n "amount_cents":2500 }',
                   headers={"Content-Type": "application/json; charset=utf-8"})
    assert r.status_code == 200
    sent = gw.double.business_calls[0]
    assert sent.body == b'{"amount_cents":2500,"currency":"USD"}'  # canonical re-serialization of the validated representation
    assert sent.headers["content-type"] == "application/json"


@pytest.mark.parametrize("key", ["short", "has space 0000000000", "a" * 65, ""])
async def test_bad_client_idempotency_keys_are_rejected(gw, gworld, key):
    r = await call(gw, gworld, "ops", "POST", "/orders/1042/refund", json=REFUND, headers={"Idempotency-Key": key})
    assert r.status_code == 422 and gw.double.calls == []


async def test_idempotency_keys_are_stable_and_namespaced(gw, gworld):
    for _ in range(2):
        await call(gw, gworld, "ops", "POST", "/orders/1042/refund", json=REFUND, headers={"Idempotency-Key": "client-key-0123456789"})
    first, second = (c.headers["idempotency-key"] for c in gw.double.business_calls)
    assert first == second and first.startswith("wk-") and "client-key" not in first
    r = await call(gw, gworld, "ops", "POST", "/orders/1042/refund", json=REFUND)
    assert gw.double.business_calls[-1].headers["idempotency-key"] == "wr-" + uuid.UUID(r.headers["x-request-id"]).hex
    await call(gw, gworld, "ops", "GET", "/orders/1042")
    assert "idempotency-key" not in gw.double.business_calls[-1].headers  # reads get none


# ------------------------------------------------------------------ enforcement: ALLOW, DENY, REVIEW
async def test_allow_with_context_forwards_the_validated_request(gw, gworld, engine):
    r = await call(gw, gworld, "ops", "GET", "/orders/1042")
    assert r.status_code == 200
    assert [(c.kind, c.path) for c in gw.double.calls] == [("context", "/internal/context/orders/1042"), ("business", "/orders/1042")]
    (row,) = await requests_for(engine, gworld)
    assert (row.decision, row.reason_code, row.execution_status, row.operation_id) == ("ALLOW", "allowed", "confirmed_response", "orders.read")


async def test_review_is_a_202_pending_approval_that_never_dispatches(gw, gworld, engine):
    # Specification 07: REVIEW now creates a pending approval (202). It still never dispatches anything.
    r = await call(gw, gworld, "ops", "POST", "/orders/1042/refund", json={"amount_cents": 5001, "currency": "USD"})
    assert r.status_code == 202 and r.json()["status"] == "pending" and r.json()["reason_code"] == "review_required"
    assert gw.double.business_calls == []
    (row,) = await requests_for(engine, gworld)
    assert (row.decision, row.reason_code, row.execution_status) == ("REVIEW", "review_required", "not_dispatched")
    assert row.evidence and {e["effect"] for e in row.evidence} == {"allow", "review"}
    async with engine.connect() as c:
        approvals = (await c.execute(text("select status, api_request_id from approvals where organization_id = :o"), {"o": gworld.tenant.org_id})).all()
    assert [(a.status, a.api_request_id) for a in approvals] == [("pending", row.id)]
    assert gworld.policies["ops-refund"]["id"] not in r.text  # evidence is recorded, not returned


async def test_the_review_threshold_is_exact(gw, gworld):
    assert (await call(gw, gworld, "ops", "POST", "/orders/1042/refund", json={"amount_cents": 5000, "currency": "USD"})).status_code == 200
    assert (await call(gw, gworld, "ops", "POST", "/orders/1042/refund", json={"amount_cents": 5001, "currency": "USD"})).status_code == 202
    assert len(gw.double.business_calls) == 1


async def test_explicit_deny_never_dispatches(gw, gworld, engine):
    r = await call(gw, gworld, "ops", "DELETE", "/orders/1042")
    assert r.status_code == 403 and error_of(r)["code"] == "access_denied" and error_of(r)["reason_code"] == "explicit_deny"
    assert gw.double.business_calls == []
    (row,) = await requests_for(engine, gworld)
    assert (row.decision, row.reason_code, row.execution_status) == ("DENY", "explicit_deny", "not_dispatched")


async def test_requests_that_cannot_be_authorized_cause_no_upstream_call_at_all(gw, gworld, engine):
    # Inventory Scout has no policy for orders: rejected before even the context call.
    for method, path, kwargs in (("GET", "/orders/1042", {}), ("GET", "/orders/1042/tracking", {}), ("DELETE", "/orders/1042", {}),
                                 ("GET", "/reports/revenue", {}), ("GET", "/customers/customer_001", {}),
                                 ("POST", "/orders/1042/refund", {"json": REFUND})):
        r = await call(gw, gworld, "scout", method, path, **kwargs)
        assert r.status_code == 403 and error_of(r)["reason_code"] == "no_applicable_policy", (method, path)
    assert gw.double.calls == []
    assert {r.reason_code for r in await requests_for(engine, gworld)} == {"no_applicable_policy"}
    assert (await call(gw, gworld, "scout", "GET", "/inventory")).status_code == 200


async def test_agents_only_get_what_their_own_policies_grant(gw, gworld):
    assert (await call(gw, gworld, "picky", "GET", "/products")).status_code == 403  # picky has no products policy
    assert (await call(gw, gworld, "ops", "GET", "/inventory")).status_code == 403
    assert (await call(gw, gworld, "ops", "GET", "/reports/revenue")).status_code == 403
    assert gw.double.business_calls == []


async def test_disabled_policies_stop_granting_on_the_next_request(gw, gworld):
    assert (await call(gw, gworld, "scout", "GET", "/products")).status_code == 200
    pol = gworld.policies["inventory-scout-read"]
    assert (await gworld.tenant.post(f"/api/v1/policies/{pol['id']}/disable", {"expected_version": 1})).status_code == 200
    r = await call(gw, gworld, "scout", "GET", "/products")
    assert r.status_code == 403 and error_of(r)["reason_code"] == "no_applicable_policy"
    assert len(gw.double.business_calls) == 1


async def test_policy_changes_apply_to_the_next_request_with_versions_in_evidence(gw, gworld, engine):
    pol = gworld.policies["ops-refund"]
    await call(gw, gworld, "ops", "POST", "/orders/1042/refund", json={"amount_cents": 3000, "currency": "USD"})
    stricter = [{"id": "open", "effect": "allow", "conditions": []},
                {"id": "large", "effect": "review", "conditions": [{"field": "request.body.amount_cents", "op": "gt", "value": 1000}]}]
    assert (await gworld.tenant.patch(f"/api/v1/policies/{pol['id']}", {"expected_version": 1, "rules": stricter})).status_code == 200
    r = await call(gw, gworld, "ops", "POST", "/orders/1042/refund", json={"amount_cents": 3000, "currency": "USD"})
    assert r.status_code == 202 and r.json()["status"] == "pending"
    rows = await requests_for(engine, gworld)
    assert [(x.decision, {e["policy_version"] for e in x.evidence}) for x in rows] == [("ALLOW", {1}), ("REVIEW", {2})]


# ------------------------------------------------------------------ delegated agents
async def test_delegated_agents_are_denied_everything_before_any_upstream_call(gw, gworld, engine):
    cases = [("GET", "/products", {}), ("GET", "/orders/1042", {}), ("GET", "/orders/1042/tracking", {}),
             ("POST", "/orders/1042/refund", {"json": REFUND}), ("DELETE", "/orders/1042", {})]
    for method, path, kwargs in cases:
        r = await call(gw, gworld, "assistant", method, path, headers={"X-Warden-Customer-Id": "customer_001", "X-Customer-Id": "customer_001"}, **kwargs)
        assert r.status_code == 403 and error_of(r)["code"] == "access_denied" and error_of(r)["reason_code"] == "delegation_required", (method, path)
    assert gw.double.calls == []  # no context call, no business call
    rows = await requests_for(engine, gworld)
    assert len(rows) == len(cases) and {(r.decision, r.reason_code, r.execution_status) for r in rows} == {("DENY", "delegation_required", "not_dispatched")}


async def test_a_delegated_agents_claimed_identity_is_never_trusted(gw, gworld):
    for headers in ({"X-Warden-Customer-Id": "customer_001"}, {"X-Customer-Id": "customer_001"}, {"X-User-Id": "customer_001"}):
        r = await call(gw, gworld, "assistant", "GET", "/orders/1042", headers=headers)
        assert r.status_code == 403
    assert gw.double.calls == []


# ------------------------------------------------------------------ trusted context
async def test_attributes_come_only_from_the_upstream_context(gw, gworld):
    gw.double.contexts["1042"] = {"resource_type": "order", "resource_id": "1042", "owner_id": "customer_001", "status": "delivered"}
    gw.double.contexts["1043"] = {"resource_type": "order", "resource_id": "1043", "owner_id": "customer_001", "status": "shipped"}
    assert (await call(gw, gworld, "picky", "GET", "/orders/1042", headers={"X-Order-Status": "shipped"})).status_code == 200
    r = await call(gw, gworld, "picky", "GET", "/orders/1043", headers={"X-Order-Status": "delivered", "X-Resource-Status": "delivered"})
    assert r.status_code == 403 and error_of(r)["reason_code"] == "no_matching_allow"
    assert [c.path for c in gw.double.business_calls] == ["/orders/1042"]


@pytest.mark.parametrize(
    "behavior,status,reason",
    [
        ({"resource_type": "order", "resource_id": "9999", "owner_id": "x", "status": "delivered"}, 502, "context_invalid"),
        ({"resource_type": "customer", "resource_id": "1042", "owner_id": "x"}, 502, "context_invalid"),
        ({"resource_type": "order", "resource_id": 1042, "owner_id": "x"}, 502, "context_invalid"),
        ({"resource_type": "order", "resource_id": "1042", "owner_id": 5}, 502, "context_invalid"),
        ({"resource_type": "order", "resource_id": "1042", "status": 1.5}, 502, "context_invalid"),
        ({"resource_type": "order", "resource_id": "1042", "status": ["a"]}, 502, "context_invalid"),
        ({"resource_id": "1042"}, 502, "context_invalid"),
        ({}, 502, "context_invalid"),
        (500, 503, "context_unavailable"), (503, 503, "context_unavailable"), (401, 503, "context_unavailable"),
        (httpx.ConnectError("refused"), 503, "context_unavailable"),
        (httpx.ReadTimeout("slow"), 503, "context_unavailable"),
    ],
)
async def test_missing_malformed_or_unavailable_context_fails_closed(gw, gworld, engine, behavior, status, reason):
    gw.double.contexts["1042"] = behavior
    r = await call(gw, gworld, "ops", "GET", "/orders/1042")
    assert r.status_code == status
    assert gw.double.business_calls == []
    (row,) = await requests_for(engine, gworld)
    assert (row.decision, row.reason_code, row.execution_status) == ("DENY", reason, "not_dispatched")


async def test_a_missing_resource_looks_like_an_unauthorized_one(gw, gworld, engine):
    gw.double.contexts["1042"] = 404
    missing = await call(gw, gworld, "ops", "GET", "/orders/1042")
    gw.double.contexts["1043"] = {"resource_type": "order", "resource_id": "1043", "owner_id": "c", "status": "shipped"}
    unauthorized = await call(gw, gworld, "picky", "GET", "/orders/1043")
    for r in (missing, unauthorized):
        assert r.status_code == 403 and error_of(r)["code"] == "access_denied" and error_of(r)["reason_code"] == "no_matching_allow"
    assert error_of(missing)["explanation"] == error_of(unauthorized)["explanation"]
    rows = await requests_for(engine, gworld)
    assert rows[0].reason_code == "resource_unavailable"  # the precise reason is recorded, not shown
    assert gw.double.business_calls == []


async def test_context_is_only_requested_from_the_configured_origin_with_trusted_headers(gw, gworld, settings):
    await call(gw, gworld, "ops", "GET", "/orders/1042", headers={"Cookie": "x=1", "X-Warden-Customer-Id": "evil"})
    ctx = gw.double.context_calls[0]
    assert ctx.headers["authorization"] == "Bearer " + settings.merchanthub_service_credential.get_secret_value()
    assert "cookie" not in ctx.headers and "x-warden-customer-id" not in ctx.headers
    assert ctx.path == "/internal/context/orders/1042"


# ------------------------------------------------------------------ spoofing and leakage
async def test_nothing_from_the_incoming_request_reaches_the_upstream_except_validated_data(gw, gworld, settings):
    spoof = {"Cookie": "warden_session=abc; other=1", "X-Warden-Customer-Id": "customer_002", "X-Warden-Agent-Id": str(uuid.uuid4()),
             "X-Warden-Organization-Id": str(uuid.uuid4()), "X-Warden-Request-Id": "spoofed", "X-Forwarded-For": "1.2.3.4",
             "Proxy-Authorization": "Basic x", "Connection": "keep-alive, X-Secret", "X-Secret": "s", "Forwarded": "for=1.1.1.1",
             "Idempotency-Key": "client-key-0123456789", "X-Amz-Security-Token": "t", "Referer": "https://evil.example/"}
    r = await call(gw, gworld, "ops", "POST", "/orders/1042/refund", json=REFUND, headers=spoof)
    assert r.status_code == 200
    sent = gw.double.business_calls[0]
    allowed = {"authorization", "accept", "accept-encoding", "user-agent", "x-warden-agent-id", "x-warden-organization-id",
               "x-warden-request-id", "content-type", "idempotency-key", "host", "content-length"}
    assert set(sent.headers) <= allowed | {"connection"}, set(sent.headers) - allowed
    assert sent.headers.get("connection", "keep-alive") == "keep-alive"  # the client's own hop-by-hop value, not the caller's
    assert "x-secret" not in sent.headers and "s" not in [v for k, v in sent.headers.items() if k.startswith("x-")]
    assert sent.headers["authorization"] == "Bearer " + settings.merchanthub_service_credential.get_secret_value()
    assert sent.headers["x-warden-agent-id"] == gworld.agents["ops"]["id"]
    assert sent.headers["x-warden-organization-id"] == str(gworld.tenant.org_id)
    assert sent.headers["x-warden-request-id"] == r.headers["x-request-id"]
    assert "x-warden-customer-id" not in sent.headers  # no customer identity for independent agents
    assert gworld.tokens["ops"] not in repr(sent.headers) and "customer_002" not in repr(sent.headers)


async def test_the_service_credential_never_leaks(gw, gworld, engine, settings, caplog):
    secret = settings.merchanthub_service_credential.get_secret_value()
    with caplog.at_level(logging.DEBUG):
        responses = [
            await call(gw, gworld, "ops", "GET", "/orders/1042"),
            await call(gw, gworld, "ops", "POST", "/orders/1042/refund", json={"amount_cents": 9999, "currency": "USD"}),
            await call(gw, gworld, "ops", "DELETE", "/orders/1042"),
            await call(gw, gworld, "scout", "GET", "/orders/1042"),
        ]
    for r in responses:
        assert secret not in r.text and secret not in repr(dict(r.headers))
    assert secret not in caplog.text
    async with engine.connect() as c:
        dump = repr((await c.execute(text("select * from api_requests"))).all()) + repr((await c.execute(text("select * from audit_events"))).all())
    assert secret not in dump
    assert gworld.tokens["ops"] not in caplog.text and gworld.tokens["ops"] not in dump


async def test_internal_context_paths_are_not_reachable_through_the_gateway(gw, gworld):
    for path in ("/internal/context/orders/1042", "/internal/context/customers/customer_001", "/internal", "/health"):
        r = await call(gw, gworld, "ops", "GET", path)
        assert r.status_code == 404
    assert gw.double.calls == []
