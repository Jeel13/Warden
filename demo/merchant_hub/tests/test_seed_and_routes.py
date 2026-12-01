from sqlalchemy import text

from merchant_hub.database import init_schema, session_factory
from merchant_hub.seed import seed

# Approved routes. Anything else (reset, seed, admin, debug) must not exist.
APPROVED_ROUTES = {
    ("GET", "/health"), ("GET", "/products"), ("GET", "/inventory"), ("GET", "/orders/{order_id}"),
    ("GET", "/orders/{order_id}/tracking"), ("POST", "/orders/{order_id}/refund"), ("DELETE", "/orders/{order_id}"),
    ("GET", "/customers/{customer_id}"), ("GET", "/reports/revenue"),
    ("GET", "/internal/context/orders/{order_id}"), ("GET", "/internal/context/customers/{customer_id}"),
    ("GET", "/internal/context/customers/{customer_id}/entitlements"), ("POST", "/internal/identity/assertions"),
    # Specification 10: per-session demonstration fixtures (service credential, never via the gateway).
    ("POST", "/internal/demo-fixtures/{prefix}"), ("POST", "/internal/demo-fixtures/{prefix}/suspend"),
}


def flatten(routes):
    for route in routes:
        inner = getattr(route, "original_router", None)
        if inner is not None:
            yield from flatten(inner.routes)
        else:
            yield route


async def test_only_approved_routes_are_mounted(app):
    mounted = {(m, r.path) for r in flatten(app.routes) for m in getattr(r, "methods", set()) - {"HEAD", "OPTIONS"}}
    assert mounted == APPROVED_ROUTES


async def test_no_reset_or_management_paths(client):
    for path in ("/reset", "/seed", "/admin", "/debug", "/internal/reset", "/internal/seed"):
        for method in ("GET", "POST", "DELETE"):
            assert (await client.request(method, path)).status_code in (404, 405)


async def test_init_schema_and_seed_are_idempotent_and_keep_refunds(client, engine, settings):
    await init_schema(engine)
    await init_schema(engine)
    await client.post("/orders/1042/refund", json={"amount_cents": 2500, "currency": "USD"},
                      headers={"Idempotency-Key": "seed-test-key-000001"})
    async with session_factory(engine)() as session:
        await seed(session, settings)
        await seed(session, settings)
    async with engine.connect() as conn:
        counts = (await conn.execute(text("select (select count(*) from customers), (select count(*) from orders), "
                                          "(select count(*) from refunds), (select refunded_cents from orders where id=1042)"))).one()
    assert tuple(counts) == (2, 4, 1, 2500)
