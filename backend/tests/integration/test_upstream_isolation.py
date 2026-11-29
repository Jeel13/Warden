"""Integration tests can never reach the development MerchantHub: not through the shared application fixture,
not through an application built with the default upstream, and not through an ad hoc HTTP client."""
import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from app.main import create_app
from tests.integration.gateway_support import bearer, build_gateway_world
pytestmark = pytest.mark.integration
async def _products(app, world):
    async with AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://localhost") as c:
        return await c.get("/gateway/merchanthub/products", headers=bearer(world.tokens["scout"]))  # an ALLOW
async def _execution(engine, request_id):
    async with engine.connect() as c:
        return (await c.execute(text("select decision, execution_status, upstream_status from api_requests where id = :i"),
                                {"i": request_id})).one()
async def test_the_shared_app_fixture_refuses_every_upstream_call(app, make_tenant, settings, engine):
    world = await build_gateway_world(await make_tenant(), settings)
    r = await _products(app, world)
    assert r.status_code == 502 and r.json()["error"]["execution_status"] == "failed_pre_dispatch"
    assert tuple(await _execution(engine, r.headers["x-request-id"])) == ("ALLOW", "failed_pre_dispatch", None)
async def test_an_app_with_the_default_upstream_cannot_reach_the_development_hub(make_tenant, settings, engine, migrated_database):
    default_app = create_app(settings, engine)  # no transport override: the configured development origin
    world = await build_gateway_world(await make_tenant(), settings)
    r = await _products(default_app, world)
    assert r.status_code == 502 and r.json()["error"]["execution_status"] == "failed_pre_dispatch"
    assert tuple(await _execution(engine, r.headers["x-request-id"])) == ("ALLOW", "failed_pre_dispatch", None)
async def test_ad_hoc_clients_cannot_reach_the_development_hub(settings, development_upstream_blocked):
    assert ("merchant-hub", 9000) in development_upstream_blocked or settings.merchanthub_base_url != "http://merchant-hub:9000"
    with pytest.raises(httpx.ConnectError, match="development MerchantHub"):
        async with httpx.AsyncClient() as c:
            await c.get(settings.merchanthub_base_url + "/health")
    with pytest.raises(httpx.ConnectError, match="development MerchantHub"):
        httpx.get(settings.merchanthub_base_url + "/health")
async def test_the_isolated_hub_stays_reachable(hub_settings, hub):
    async with httpx.AsyncClient() as c:
        assert (await c.get(hub_settings.merchanthub_base_url + "/health")).status_code == 200
