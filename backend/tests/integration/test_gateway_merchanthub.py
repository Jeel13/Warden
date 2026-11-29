"""Warden to a real MerchantHub over real HTTP: the isolated instance on `merchanthub_e2e` (same code and seed), never the
development service. Reads and denials only."""

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from app.main import create_app
from tests.integration.gateway_support import bearer, build_gateway_world, error_of

pytestmark = pytest.mark.integration
G = "/gateway/merchanthub"


@pytest.fixture
async def app(hub_settings, engine, migrated_database, hub):
    return create_app(hub_settings, engine)  # the real upstream client, no transport override, isolated hub origin


@pytest.fixture
async def real(app, hub_settings, make_tenant):
    world = await build_gateway_world(await make_tenant(), hub_settings)
    async with AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://localhost") as client:
        yield client, world


async def get(client, world, who, path):
    return await client.get(G + path, headers=bearer(world.tokens[who]))


async def test_independent_reads_reach_the_real_upstream(real, engine):
    client, world = real
    products = await get(client, world, "scout", "/products")
    assert products.status_code == 200 and {p["id"] for p in products.json()} >= {"prod_001", "prod_002"}
    inventory = await get(client, world, "scout", "/inventory")
    assert inventory.status_code == 200 and all("quantity" in i for i in inventory.json())
    async with engine.connect() as c:
        rows = (await c.execute(text("select operation_id, decision, execution_status, upstream_status from api_requests "
                                     "where organization_id = :o order by created_at"), {"o": world.tenant.org_id})).all()
    assert [tuple(r) for r in rows] == [("products.read", "ALLOW", "confirmed_response", 200),
                                       ("inventory.read", "ALLOW", "confirmed_response", 200)]


async def test_real_trusted_context_is_used_for_resource_decisions(real):
    client, world = real
    order = await get(client, world, "ops", "/orders/1042")  # context from /internal/context/orders/1042, then the read
    assert order.status_code == 200 and order.json()["order_id"] == 1042 and order.json()["customer_id"] == "customer_001"
    tracking = await get(client, world, "ops", "/orders/1043/tracking")
    assert tracking.status_code == 200 and tracking.json()["status"] == "in_transit"
    # the picky agent may only read delivered orders: the real context says 1042 is delivered and 1043 is shipped
    assert (await get(client, world, "picky", "/orders/1042")).status_code == 200
    shipped = await get(client, world, "picky", "/orders/1043")
    assert shipped.status_code == 403 and error_of(shipped)["reason_code"] == "no_matching_allow"


async def test_a_nonexistent_resource_is_indistinguishable_from_an_unauthorized_one(real, engine):
    client, world = real
    missing = await get(client, world, "ops", "/orders/999999")
    shipped = await get(client, world, "picky", "/orders/1043")
    assert missing.status_code == shipped.status_code == 403
    assert error_of(missing)["reason_code"] == error_of(shipped)["reason_code"] == "no_matching_allow"
    async with engine.connect() as c:
        reason = (await c.execute(text("select reason_code from api_requests where id = :i"), {"i": missing.headers["x-request-id"]})).scalar_one()
    assert reason == "resource_unavailable"


async def test_denials_never_reach_the_real_upstream(real):
    client, world = real
    for who, path in (("scout", "/orders/1042"), ("scout", "/reports/revenue"), ("assistant", "/products"),
                      ("assistant", "/orders/1042")):
        r = await get(client, world, who, path)
        assert r.status_code == 403, (who, path)
    r = await client.delete(G + "/orders/1042", headers=bearer(world.tokens["scout"]))
    assert r.status_code == 403 and error_of(r)["reason_code"] == "no_applicable_policy"
    r = await client.delete(G + "/orders/1042", headers=bearer(world.tokens["ops"]))
    assert r.status_code == 403 and error_of(r)["reason_code"] == "explicit_deny"
    still_there = await get(client, world, "ops", "/orders/1042")
    assert still_there.status_code == 200  # the order was never deleted
