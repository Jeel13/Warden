import asyncio

import pytest
from sqlalchemy import text

from tests.conftest import as_customer

KEY = "refund-key-0000000001"
OK = {"amount_cents": 2500, "currency": "USD"}


def hdr(key=KEY, **extra):
    return {"Idempotency-Key": key, **extra}


async def refund(client, order=1042, body=None, key=KEY, headers=None):
    return await client.post(f"/orders/{order}/refund", json=OK if body is None else body, headers={**hdr(key), **(headers or {})})


async def balance(engine, order=1042):
    async with engine.connect() as conn:
        row = (await conn.execute(text("select refunded_cents, (select count(*) from refunds where order_id=:o), "
                                       "(select coalesce(sum(amount_cents),0) from refunds where order_id=:o) from orders where id=:o"),
                                  {"o": order})).one()
    return tuple(row)


async def test_successful_simulated_refund(client, engine):
    r = await refund(client)
    assert r.status_code == 201
    body = r.json()
    assert body["simulated"] is True and body["status"] == "simulated"
    assert body["amount_cents"] == 2500 and body["refundable_amount_cents"] == 9500
    assert await balance(engine) == (2500, 1, 2500)


@pytest.mark.parametrize(
    "body",
    [
        {"amount_cents": 0, "currency": "USD"}, {"amount_cents": -5, "currency": "USD"},
        {"amount_cents": 25.5, "currency": "USD"}, {"amount_cents": 25.0, "currency": "USD"},
        {"amount_cents": "2500", "currency": "USD"}, {"amount_cents": True, "currency": "USD"},
        {"amount_cents": None, "currency": "USD"}, {"amount_cents": 100_000_001, "currency": "USD"},
        {"amount_cents": 2500}, {"currency": "USD"}, {"amount_cents": 2500, "currency": "EUR"},
        {"amount_cents": 2500, "currency": "usd"}, {"amount_cents": 2500, "currency": "USD", "extra": 1},
        {"amount_cents": 2500, "currency": "USD", "reason": "x" * 201},
        {"amount_cents": 2500, "currency": "USD", "reason": 5}, [], "text", 5, None,
    ],
)
async def test_invalid_bodies_rejected_and_never_change_balance(client, engine, body):
    r = await client.post("/orders/1042/refund", json=body, headers=hdr())
    assert r.status_code in (400, 415, 422)  # `None` sends no body or content type at all
    assert await balance(engine) == (0, 0, 0)


@pytest.mark.parametrize("raw", [
    b'{"amount_cents": 100, "amount_cents": 200, "currency": "USD"}',
    b'{"amount_cents": 100, "currency": "USD", "currency": "USD"}',
    b'{"amount_cents": NaN, "currency": "USD"}', b'{"amount_cents": Infinity, "currency": "USD"}',
    b'{"amount_cents": 100, "currency": "USD"', b"", b"\xff\xfe", b'{"a":' * 700,
    b'{"amount_cents": 1e2, "currency": "USD"}',
])
async def test_malformed_or_ambiguous_json_rejected(client, engine, raw):
    r = await client.post("/orders/1042/refund", content=raw, headers={**hdr(), "Content-Type": "application/json"})
    assert r.status_code in (400, 422)
    assert await balance(engine) == (0, 0, 0)


async def test_oversized_and_wrong_content_type_rejected(client, engine):
    big = b'{"amount_cents": 100, "currency": "USD", "reason": "' + b"x" * 5000 + b'"}'
    r = await client.post("/orders/1042/refund", content=big, headers={**hdr(), "Content-Type": "application/json"})
    assert r.status_code == 413
    r = await client.post("/orders/1042/refund", content=b"amount_cents=100", headers={**hdr(), "Content-Type": "text/plain"})
    assert r.status_code == 415
    assert await balance(engine) == (0, 0, 0)


@pytest.mark.parametrize("key", ["short", "has space 0000000000", "bad/key/0000000000000", "k" * 65, ""])
async def test_idempotency_key_required_and_validated(client, key):
    headers = {"Idempotency-Key": key} if key else {}
    r = await client.post("/orders/1042/refund", json=OK, headers=headers)
    assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_idempotency_key"


async def test_replay_returns_original_without_changing_balance(client, engine):
    first = await refund(client)
    second = await refund(client)
    assert (first.status_code, second.status_code) == (201, 200)
    assert second.json()["refund_id"] == first.json()["refund_id"]
    assert await balance(engine) == (2500, 1, 2500)


async def test_same_key_with_different_parameters_rejected(client, engine):
    await refund(client)
    for body, order in (({"amount_cents": 2600, "currency": "USD"}, 1042), (OK, 1043)):
        r = await refund(client, order=order, body=body)
        assert r.status_code == 409 and r.json()["error"]["code"] == "idempotency_key_conflict"
    assert await balance(engine) == (2500, 1, 2500)
    assert await balance(engine, 1043) == (0, 0, 0)


async def test_balance_enforced_down_to_the_last_cent(client, engine):
    assert (await refund(client, body={"amount_cents": 11999, "currency": "USD"}, key="k-big-0000000000001")).status_code == 201
    r = await refund(client, body={"amount_cents": 2, "currency": "USD"}, key="k-over-000000000001")
    assert r.status_code == 409 and r.json()["error"]["code"] == "refund_exceeds_balance"
    assert (await refund(client, body={"amount_cents": 1, "currency": "USD"}, key="k-last-00000000001")).status_code == 201
    r = await refund(client, body={"amount_cents": 1, "currency": "USD"}, key="k-none-00000000001")
    assert r.status_code == 409
    assert await balance(engine) == (12000, 2, 12000)


async def test_cancelled_orders_are_not_refundable(client, engine):
    async with engine.begin() as conn:
        await conn.execute(text("update orders set status='cancelled' where id=2045"))
    r = await refund(client, order=2045)
    assert r.status_code == 409 and r.json()["error"]["code"] == "order_not_refundable"
    assert (await client.get("/internal/context/orders/2045")).json()["refundable_amount_cents"] == 0


async def test_ownership_checked_before_replay(client):
    await refund(client, headers=as_customer("customer_001"))
    stranger = await refund(client, headers=as_customer("customer_002"))
    assert stranger.status_code == 404  # cannot read or replay another customer's refund
    assert "refund_id" not in stranger.text
    owner = await refund(client, headers=as_customer("customer_001"))
    assert owner.status_code == 200


async def test_database_enforces_the_balance_invariant(engine):
    from sqlalchemy.exc import IntegrityError
    with pytest.raises(IntegrityError):
        async with engine.begin() as conn:
            await conn.execute(text("update orders set refunded_cents = total_cents + 1 where id = 1042"))


async def test_concurrent_refunds_never_exceed_the_balance(client, engine):
    # Order 1043 totals 4500. Twenty concurrent 1000-cent refunds with distinct keys: exactly four fit.
    results = await asyncio.gather(*[
        refund(client, order=1043, body={"amount_cents": 1000, "currency": "USD"}, key=f"concurrent-key-{i:08d}")
        for i in range(20)
    ])
    codes = sorted(r.status_code for r in results)
    assert codes.count(201) == 4 and codes.count(409) == 16
    assert await balance(engine, 1043) == (4000, 4, 4000)


async def test_concurrent_requests_with_one_key_create_one_refund(client, engine):
    results = await asyncio.gather(*[refund(client, key="same-key-00000000001") for _ in range(10)])
    assert sorted(r.status_code for r in results).count(201) == 1
    assert {r.status_code for r in results} == {200, 201}
    assert len({r.json()["refund_id"] for r in results}) == 1
    assert await balance(engine) == (2500, 1, 2500)


async def test_same_key_racing_across_orders_cannot_double_spend(client, engine):
    results = await asyncio.gather(
        refund(client, order=1042, key="cross-order-key-000001"),
        refund(client, order=1043, key="cross-order-key-000001"),
    )
    assert sorted(r.status_code for r in results) == [201, 409]
    refunded_total = (await balance(engine, 1042))[0] + (await balance(engine, 1043))[0]
    assert refunded_total == 2500
