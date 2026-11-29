"""Failure handling: persistence failures, unknown outcomes, network failures, origin restriction, raw paths."""

import asyncio
import json
import uuid

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from app.gateway import recorder as recorder_module
from app.main import create_app
from tests.integration.gateway_support import (
    UpstreamDouble, asgi_call, bearer, build_gateway_world, error_of, json_response,
)

pytestmark = pytest.mark.integration
G = "/gateway/merchanthub"
REFUND = {"amount_cents": 2500, "currency": "USD"}


@pytest.fixture
async def double():
    return UpstreamDouble()


@pytest.fixture
async def app(settings, engine, migrated_database, double):
    return create_app(settings, engine, upstream_transport=double.transport())


@pytest.fixture
async def client(app):
    async with AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://localhost") as c:
        yield c


@pytest.fixture
async def gworld(make_tenant, settings):
    return await build_gateway_world(await make_tenant(), settings)


async def rows(engine, world):
    async with engine.connect() as c:
        return (await c.execute(text("select * from api_requests where organization_id = :o order by created_at, id"), {"o": world.tenant.org_id})).all()


def fail(name, after=0):
    """Make one recorder step raise PersistenceFailure (optionally after `after` successful calls)."""
    original = getattr(recorder_module.RequestRecorder, name)
    state = {"n": 0}

    async def broken(self, *args, **kwargs):
        state["n"] += 1
        if state["n"] > after:
            raise recorder_module.PersistenceFailure(name)
        return await original(self, *args, **kwargs)

    return broken


# ------------------------------------------------------------------ persistence failures
async def test_no_dispatch_when_the_decision_cannot_be_persisted(client, gworld, double, engine, monkeypatch):
    monkeypatch.setattr(recorder_module.RequestRecorder, "decision", fail("decision"))
    r = await client.post(G + "/orders/1042/refund", json=REFUND, headers=bearer(gworld.tokens["ops"]))
    assert r.status_code == 503 and error_of(r)["code"] == "dependency_unavailable"
    assert double.business_calls == []  # never dispatch without a durable decision
    (row,) = await rows(engine, gworld)
    assert (row.decision, row.execution_status) == (None, "not_dispatched")


async def test_no_dispatch_when_the_audit_event_for_the_decision_fails(client, gworld, double, engine, monkeypatch):
    from app.audit.service import audit
    original = audit.record

    async def broken(session, ctx, **kw):
        if kw.get("event_type") == "gateway.decision":
            raise RuntimeError("audit down")
        return await original(session, ctx, **kw)

    monkeypatch.setattr(audit, "record", broken)
    r = await client.get(G + "/products", headers=bearer(gworld.tokens["scout"]))
    assert r.status_code == 503 and double.business_calls == []
    (row,) = await rows(engine, gworld)
    assert (row.decision, row.execution_status) == (None, "not_dispatched")


async def test_no_processing_when_the_initial_record_cannot_be_written(client, gworld, double, monkeypatch):
    monkeypatch.setattr(recorder_module.RequestRecorder, "begin", fail("begin"))
    r = await client.get(G + "/products", headers=bearer(gworld.tokens["scout"]))
    assert r.status_code == 503 and double.calls == []


async def test_outcome_persistence_failure_reports_uncertainty_and_keeps_the_dispatch_record(client, gworld, double, engine, monkeypatch):
    monkeypatch.setattr(recorder_module.RequestRecorder, "outcome", fail("outcome"))
    r = await client.post(G + "/orders/1042/refund", json=REFUND, headers=bearer(gworld.tokens["ops"]))
    assert r.status_code == 500 and error_of(r)["code"] == "outcome_unrecorded" and error_of(r)["execution_status"] == "unknown"
    assert len(double.business_calls) == 1  # it did execute: the response must not claim otherwise
    (row,) = await rows(engine, gworld)
    assert (row.decision, row.execution_status, row.completed_at) == ("ALLOW", "dispatching", None)


# ------------------------------------------------------------------ network outcomes
@pytest.mark.parametrize(
    "exc,status,code,execution",
    [
        (httpx.ConnectError("refused"), 502, "upstream_unavailable", "failed_pre_dispatch"),
        (httpx.ConnectTimeout("slow connect"), 502, "upstream_unavailable", "failed_pre_dispatch"),
        (httpx.ReadTimeout("slow"), 504, "upstream_timeout", "unknown"),
        (httpx.WriteTimeout("slow"), 504, "upstream_timeout", "unknown"),
        (httpx.RemoteProtocolError("reset"), 504, "upstream_timeout", "unknown"),
        (httpx.ReadError("reset"), 504, "upstream_timeout", "unknown"),
    ],
)
async def test_network_failures_are_classified_without_claiming_non_execution(client, gworld, double, engine, exc, status, code, execution):
    def business(request):
        raise exc

    double.business = business
    r = await client.post(G + "/orders/1042/refund", json=REFUND, headers=bearer(gworld.tokens["ops"]))
    assert r.status_code == status and error_of(r)["code"] == code and error_of(r)["execution_status"] == execution
    (row,) = await rows(engine, gworld)
    assert (row.decision, row.execution_status, row.upstream_status) == ("ALLOW", execution, None)
    assert row.completed_at is not None
    assert len(double.business_calls) == 1  # never retried


async def test_a_timed_out_mutation_is_unknown_never_failed(client, gworld, double, engine):
    def business(request):
        raise httpx.ReadTimeout("slow")

    double.business = business
    await client.post(G + "/orders/1042/refund", json=REFUND, headers=bearer(gworld.tokens["ops"]))
    (row,) = await rows(engine, gworld)
    assert row.execution_status == "unknown"
    async with engine.connect() as c:
        events = [e[0] for e in await c.execute(text("select event_type from audit_events where target_id = :i order by created_at, id"), {"i": row.id})]
    assert events == ["gateway.decision", "gateway.execution_unknown"]


@pytest.mark.parametrize(
    "response,reason",
    [
        (lambda: httpx.Response(302, headers={"location": "http://evil.example/", "content-type": "application/json"}, content=b"{}"), "redirect"),
        (lambda: httpx.Response(200, headers={"content-type": "text/html"}, content=b"<html>"), "content_type"),
        (lambda: httpx.Response(200, headers={"content-type": "application/json"}, content=b"{bad"), "json"),
        (lambda: httpx.Response(200, headers={"content-type": "application/json"}, content=b'{"a":1,"a":2}'), "json"),
        (lambda: httpx.Response(200, headers={"content-type": "application/json"}, content=b'{"x":"' + b"a" * 70000 + b'"}'), "too_large"),
    ],
)
async def test_unacceptable_upstream_responses_are_not_passed_on(client, gworld, double, engine, response, reason):
    double.business = lambda request: response()
    r = await client.get(G + "/products", headers=bearer(gworld.tokens["scout"]))
    assert r.status_code == 502 and error_of(r)["code"] == "upstream_invalid_response"
    assert "evil.example" not in r.text and "<html>" not in r.text
    (row,) = await rows(engine, gworld)
    assert row.execution_status == "confirmed_response"  # a response was received, so the call was processed
    assert [c.path for c in double.calls] == ["/products"]  # the redirect target was never contacted


async def test_upstream_errors_pass_through_with_their_status(client, gworld, double, engine):
    double.business = lambda request: json_response(409, {"error": {"code": "refund_exceeds_balance"}})
    r = await client.post(G + "/orders/1042/refund", json=REFUND, headers=bearer(gworld.tokens["ops"]))
    assert r.status_code == 409 and r.json() == {"error": {"code": "refund_exceeds_balance"}}
    (row,) = await rows(engine, gworld)
    assert (row.execution_status, row.upstream_status) == ("confirmed_response", 409)


# ------------------------------------------------------------------ origin restriction
async def test_a_tampered_service_origin_is_refused_before_any_network_call(client, gworld, double, engine):
    async with engine.begin() as c:  # simulate a stored origin that no longer matches the configured one
        await c.execute(text("update services set upstream_base_url = 'http://evil.example:9000' where id = :i"), {"i": uuid.UUID(gworld.service_id)})
    plain = await client.get(G + "/products", headers=bearer(gworld.tokens["scout"]))
    with_context = await client.get(G + "/orders/1042", headers=bearer(gworld.tokens["ops"]))
    assert plain.status_code == 502 and error_of(plain)["execution_status"] == "failed_pre_dispatch"
    assert with_context.status_code == 503 and error_of(with_context)["reason_code"] == "destination_not_allowed"
    assert double.calls == []
    reasons = [(r.execution_status, r.reason_code) for r in await rows(engine, gworld)]
    assert reasons == [("failed_pre_dispatch", "allowed"), ("not_dispatched", "destination_not_allowed")]


async def test_requests_go_only_to_the_configured_origin(client, gworld, double, settings):
    seen = []
    original = double._respond

    def spy(request):
        seen.append((request.url.scheme, request.url.host, request.url.port))
        return original(request)

    double._respond = spy
    await client.get(G + "/orders/1042", headers={**bearer(gworld.tokens["ops"]), "Host": "evil.example", "X-Forwarded-Host": "evil.example"})
    expected = httpx.URL(settings.merchanthub_base_url)
    assert seen and set(seen) == {(expected.scheme, expected.host, expected.port)}


# ------------------------------------------------------------------ raw path at the ASGI level
UNSAFE_RAW = [
    b"/gateway/merchanthub/orders/%31", b"/gateway/merchanthub/orders%2F1042", b"/gateway/merchanthub/orders/1042%2Frefund",
    b"/gateway/merchanthub/%2e%2e/internal/context/orders/1042", b"/gateway/merchanthub/orders/1042/..%2F..%2Finternal",
    b"/gateway/merchanthub/orders/../internal/context/orders/1042", b"/gateway/merchanthub/./products",
    b"/gateway/merchanthub//products", b"/gateway/merchanthub/products/", b"/gateway/merchanthub/orders\\1042",
    b"/gateway/merchanthub/orders;1042", b"/gateway/merchanthub/orders/1042%00", b"/gateway/merchanthub/pr%6fducts",
    b"/gateway/%6derchanthub/products", b"/gateway/merchanthub/orders/%252e%252e", b"/gateway/MERCHANTHUB/products",
    b"/gateway/merchanthub/" + b"a/" * 400 + b"a",
]


@pytest.mark.parametrize("raw", UNSAFE_RAW)
async def test_unsafe_raw_paths_are_rejected_even_when_the_decoded_path_looks_safe(app, gworld, double, engine, raw):
    # The decoded `path` is set to a perfectly valid route: only the raw bytes reveal the problem.
    status, _, body = await asgi_call(app, raw, headers=bearer(gworld.tokens["ops"]), path="/gateway/merchanthub/products")
    assert status == 400 and json.loads(body)["error"]["code"] == "invalid_path", raw
    assert double.calls == []


async def test_a_missing_raw_path_fails_closed(app, gworld, double):
    status, _, body = await asgi_call(app, None, headers=bearer(gworld.tokens["scout"]), path="/gateway/merchanthub/products",
                                      raw_path_value=None)
    assert status == 400 and json.loads(body)["error"]["code"] == "invalid_path"
    status, _, _ = await asgi_call(app, None, headers=bearer(gworld.tokens["scout"]), path="/gateway/merchanthub/products",
                                   raw_path_value="/gateway/merchanthub/products")  # a str, not bytes
    assert status == 400
    assert double.calls == []


async def test_a_mount_prefix_fails_closed(app, gworld, double):
    status, _, _ = await asgi_call(app, b"/gateway/merchanthub/products", headers=bearer(gworld.tokens["scout"]), root_path="/prefix")
    assert status in (400, 404) and double.calls == []


async def test_the_raw_path_wins_over_the_decoded_path(app, gworld, double):
    # Decoded path says /products (allowed for the scout), raw path says /reports/revenue (not allowed).
    status, _, body = await asgi_call(app, b"/gateway/merchanthub/reports/revenue", headers=bearer(gworld.tokens["scout"]),
                                      path="/gateway/merchanthub/products")
    assert status == 403 and json.loads(body)["error"]["reason_code"] == "no_applicable_policy"
    assert double.calls == []


async def test_a_valid_hand_built_request_still_works(app, gworld, double):
    status, headers, body = await asgi_call(app, b"/gateway/merchanthub/products", headers=bearer(gworld.tokens["scout"]))
    assert status == 200 and [c.path for c in double.business_calls] == ["/products"]


async def test_rejected_paths_are_recorded_with_their_internal_reason(app, gworld, engine):
    await asgi_call(app, b"/gateway/merchanthub/orders%2F1042", headers=bearer(gworld.tokens["ops"]), path="/gateway/merchanthub/products")
    (row,) = await rows(engine, gworld)
    assert (row.error_code, row.reason_code, row.service_id, row.decision) == ("invalid_path", "endpoint_path", None, None)


# ------------------------------------------------------------------ concurrency
async def test_parallel_requests_each_get_their_own_record(client, gworld, double, engine):
    results = await asyncio.gather(*[client.get(G + "/products", headers=bearer(gworld.tokens["scout"])) for _ in range(10)])
    assert {r.status_code for r in results} == {200}
    recorded = await rows(engine, gworld)
    assert len(recorded) == 10 and len({r.id for r in recorded}) == 10
    assert {str(r.id) for r in recorded} == {r.headers["x-request-id"] for r in results}
