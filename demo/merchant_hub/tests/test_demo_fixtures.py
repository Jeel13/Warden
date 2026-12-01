"""Per-session demonstration fixtures (Specification 10)."""
from tests.conftest import as_customer


async def test_fixtures_are_fresh_isolated_and_usable(client):
    r = await client.post("/internal/demo-fixtures/d0123abcd")
    assert r.status_code == 201
    body = r.json()
    own, other = body["customers"]["own"], body["customers"]["other"]
    assert (own, other) == ("d0123abcd_c1", "d0123abcd_c2") and len(body["own_customer_password"]) == 16
    o1, o2 = body["orders"]["own"], body["orders"]["other"]
    assert o1 >= 500000 and o2 == o1 + 1
    ctx = (await client.get(f"/internal/context/orders/{o1}")).json()
    assert ctx["owner_id"] == own and ctx["refundable_amount_cents"] == 12000 and ctx["status"] == "delivered"
    assert (await client.get(f"/internal/context/orders/{o2}")).json()["owner_id"] == other
    ent = (await client.get(f"/internal/context/customers/{own}/entitlements")).json()
    assert "orders.refund" in ent["operations"]
    second = await client.post("/internal/demo-fixtures/d99999999")
    assert second.json()["orders"]["own"] > o2  # never reused
    assert (await client.get("/orders/1042")).json()["refunded_cents"] == 0  # the seeded dataset is untouched


async def test_password_is_hashed_and_signs_in(client):
    body = (await client.post("/internal/demo-fixtures/d00000001")).json()
    r = await client.post("/internal/identity/assertions", json={
        "username": body["customers"]["own"], "password": body["own_customer_password"], "purpose": "manage"})
    assert r.status_code == 200
    other = await client.post("/internal/identity/assertions", json={
        "username": body["customers"]["other"], "password": body["own_customer_password"], "purpose": "manage"})
    assert other.status_code == 401  # the second customer has no password at all


async def test_suspension_is_idempotent_and_blocks_sign_in(client):
    body = (await client.post("/internal/demo-fixtures/d00000002")).json()
    own = body["customers"]["own"]
    assert (await client.post("/internal/demo-fixtures/d00000002/suspend")).json() == {"suspended": 2}
    assert (await client.post("/internal/demo-fixtures/d00000002/suspend")).json() == {"suspended": 2}
    r = await client.post("/internal/identity/assertions", json={"username": own, "password": body["own_customer_password"], "purpose": "manage"})
    assert r.status_code == 401
    assert (await client.get(f"/internal/context/customers/{own}/entitlements")).json()["operations"] == []


async def test_duplicates_bad_prefixes_delegated_callers_and_anonymous_are_refused(client, anon):
    assert (await client.post("/internal/demo-fixtures/d00000003")).status_code == 201
    assert (await client.post("/internal/demo-fixtures/d00000003")).status_code == 409
    for bad in ("customer_001", "d0000000", "D00000004", "d0000000g", "x00000004"):
        assert (await client.post(f"/internal/demo-fixtures/{bad}")).status_code in (404, 422)
    assert (await client.post("/internal/demo-fixtures/d00000005", headers=as_customer("customer_001"))).status_code == 403
    assert (await anon.post("/internal/demo-fixtures/d00000006")).status_code == 401
