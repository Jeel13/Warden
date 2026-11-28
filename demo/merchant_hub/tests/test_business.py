import pytest

from tests.conftest import as_customer

C1, C2 = as_customer("customer_001"), as_customer("customer_002")


async def test_independent_reads(client):
    assert len((await client.get("/products")).json()) == 4
    assert len((await client.get("/inventory")).json()) == 4
    order = (await client.get("/orders/1042")).json()
    assert order == {"order_id": 1042, "customer_id": "customer_001", "status": "delivered", "total_cents": 12000,
                     "refunded_cents": 0, "refundable_amount_cents": 12000, "currency": "USD"}
    assert (await client.get("/customers/customer_002")).json() == {"customer_id": "customer_002", "name": "Blake Example"}


async def test_tracking_is_derived_from_status(client):
    assert (await client.get("/orders/1042/tracking")).json() == {"order_id": 1042, "tracking_number": "TRK-1042", "status": "delivered"}
    assert (await client.get("/orders/1043/tracking")).json()["status"] == "in_transit"
    assert (await client.get("/orders/2046/tracking")).json() == {"order_id": 2046, "tracking_number": None, "status": "label_pending"}


async def test_revenue_sums_non_deleted_orders(client):
    assert (await client.get("/reports/revenue")).json() == {
        "currency": "USD", "gross_cents": 28400, "refunded_cents": 0, "net_cents": 28400}
    await client.delete("/orders/2046")
    assert (await client.get("/reports/revenue")).json()["gross_cents"] == 25400


@pytest.mark.parametrize("path", ["/orders/{}", "/orders/{}/tracking"])
async def test_delegated_caller_cannot_see_another_customers_order(client, path):
    assert (await client.get(path.format(1042), headers=C1)).status_code == 200
    foreign = await client.get(path.format(1042), headers=C2)
    missing = await client.get(path.format(9999), headers=C2)
    assert foreign.status_code == 404
    assert foreign.json() == missing.json()  # indistinguishable from a missing order


async def test_context_endpoints_do_not_apply_the_delegated_filter(client):
    # Warden is the only caller of context endpoints and must see the true owner.
    r = await client.get("/internal/context/orders/1042", headers=C2)
    assert r.status_code == 200 and r.json()["owner_id"] == "customer_001"


async def test_delegated_ownership_for_mutations_and_customers(client):
    assert (await client.delete("/orders/1042", headers=C2)).status_code == 404
    assert (await client.get("/orders/1042")).status_code == 200  # untouched
    r = await client.post("/orders/1042/refund", headers={**C2, "Idempotency-Key": "k" * 20},
                          json={"amount_cents": 100, "currency": "USD"})
    assert r.status_code == 404
    assert (await client.get("/customers/customer_001", headers=C1)).status_code == 200
    assert (await client.get("/customers/customer_001", headers=C2)).status_code == 404
    assert (await client.get("/customers/nobody", headers=C2)).status_code == 404


async def test_delegated_restrictions_and_open_catalog(client):
    assert (await client.get("/products", headers=C1)).status_code == 200
    for path in ("/inventory", "/reports/revenue"):
        r = await client.get(path, headers=C1)
        assert r.status_code == 403 and r.json()["error"]["code"] == "forbidden_for_delegated"


@pytest.mark.parametrize("bad", ["0", "01", "-1", "+5", "1_0", "1.5", "abc", "1234567890", "%31", "١٢"])
async def test_order_id_validation(client, bad):
    assert (await client.get(f"/orders/{bad}")).status_code in (404, 422)
    assert (await client.get(f"/orders/{bad}")).status_code != 200


async def test_customer_id_validation(client):
    for bad in ("Customer_001", "a" * 65, "cust%20x"):
        assert (await client.get(f"/customers/{bad}")).status_code in (404, 422)


async def test_soft_delete_behaves_as_nonexistent(client):
    assert (await client.delete("/orders/2046")).json() == {"order_id": 2046, "status": "deleted"}
    for method, path in (("GET", "/orders/2046"), ("GET", "/orders/2046/tracking"), ("DELETE", "/orders/2046"),
                         ("GET", "/internal/context/orders/2046")):
        assert (await client.request(method, path)).status_code == 404
    r = await client.post("/orders/2046/refund", headers={"Idempotency-Key": "k" * 20}, json={"amount_cents": 1, "currency": "USD"})
    assert r.status_code == 404


async def test_context_is_correct(client):
    assert (await client.get("/internal/context/orders/1042")).json() == {
        "resource_type": "order", "resource_id": "1042", "owner_id": "customer_001",
        "status": "delivered", "refundable_amount_cents": 12000}
    assert (await client.get("/internal/context/orders/2046")).json()["owner_id"] == "customer_002"
    assert (await client.get("/internal/context/customers/customer_002")).json() == {
        "resource_type": "customer", "resource_id": "customer_002", "owner_id": "customer_002",
        "status": "active", "refundable_amount_cents": None}
    assert (await client.get("/internal/context/orders/9999")).status_code == 404
    assert (await client.get("/internal/context/customers/nobody")).status_code == 404


async def test_context_tracks_refunds(client):
    await client.post("/orders/1043/refund", headers={"Idempotency-Key": "ctx-key-0000000001"},
                      json={"amount_cents": 1500, "currency": "USD"})
    assert (await client.get("/internal/context/orders/1043")).json()["refundable_amount_cents"] == 3000
