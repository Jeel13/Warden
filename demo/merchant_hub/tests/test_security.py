"""Credential enforcement and trusted-identity handling."""

import pytest

from tests.conftest import as_customer

ROUTES = [
    ("GET", "/products"), ("GET", "/inventory"), ("GET", "/orders/1042"), ("GET", "/orders/1042/tracking"),
    ("POST", "/orders/1042/refund"), ("DELETE", "/orders/1042"), ("GET", "/customers/customer_001"),
    ("GET", "/reports/revenue"), ("GET", "/internal/context/orders/1042"),
    ("GET", "/internal/context/customers/customer_001"),
    ("GET", "/internal/context/customers/customer_001/entitlements"), ("POST", "/internal/identity/assertions"),
    ("GET", "/no-such-route"), ("POST", "/health"), ("GET", "/health/"), ("GET", "/docs"), ("GET", "/openapi.json"),
]


async def test_health_needs_no_credential(anon):
    r = await anon.get("/health")
    assert r.status_code == 200 and r.json() == {"status": "ok"}


@pytest.mark.parametrize("method,path", ROUTES)
async def test_every_other_route_requires_the_credential(anon, credential, method, path):
    responses = [
        await anon.request(method, path),
        await anon.request(method, path, headers={"Authorization": "Bearer wrong-credential-value"}),
        await anon.request(method, path, headers={"Authorization": credential}),  # no scheme
        await anon.request(method, path, headers={"Authorization": f"Basic {credential}"}),
        await anon.request(method, path, headers={"Authorization": "Bearer "}),
    ]
    assert {r.status_code for r in responses} == {401}
    assert len({r.text for r in responses}) == 1  # identical body whatever was wrong


async def test_credential_prefix_is_not_enough(anon, credential):
    r = await anon.get("/products", headers={"Authorization": f"Bearer {credential[:-1]}"})
    assert r.status_code == 401
    r = await anon.get("/products", headers={"Authorization": f"Bearer {credential}x"})
    assert r.status_code == 401


async def test_identity_header_is_ignored_without_the_credential(anon):
    # An unauthenticated caller cannot assert an identity: it gets 401, not even a 400 for a bad value.
    for value in ("customer_001", "not valid!", ""):
        r = await anon.get("/orders/2045", headers={"X-Warden-Customer-Id": value})
        assert r.status_code == 401


async def test_malformed_or_repeated_identity_rejected_after_authentication(client):
    for value in ("Customer_001", "cust 1", "../x", "a" * 65, ""):
        r = await client.get("/orders/1042", headers={"X-Warden-Customer-Id": value})
        assert r.status_code == 400, value
    r = await client.get("/orders/1042", headers=[("X-Warden-Customer-Id", "customer_001"), ("X-Warden-Customer-Id", "customer_002")])
    assert r.status_code == 400


async def test_credential_never_appears_in_responses(client, credential):
    for path in ("/orders/1042", "/orders/999", "/orders/abc", "/nothing"):
        assert credential not in (await client.get(path)).text


async def test_authenticated_unknown_route_is_404(client):
    assert (await client.get("/no-such-route")).status_code == 404
    assert (await client.post("/products")).status_code == 405


async def test_identity_header_applies_when_authenticated(client):
    r = await client.get("/orders/2045", headers=as_customer("customer_001"))
    assert r.status_code == 404
