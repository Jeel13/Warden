"""The scripted delegated demonstration, end to end over real HTTP: a real Warden server, a real MerchantHub
server on the isolated database, real customer sign-in, consent and refunds."""

import asyncio
import importlib.util
import io
import os
import socket
from contextlib import redirect_stdout

import pytest
import uvicorn
from sqlalchemy import text

from app.main import create_app
from tests.integration.conftest import ORIGIN, PASSWORD
from tests.integration.delegation_support import world_with_controls

pytestmark = pytest.mark.integration


@pytest.fixture
async def app(hub_settings, engine, migrated_database, hub):
    return create_app(hub_settings, engine)  # the administrator API used to set up the tenant


@pytest.fixture
async def warden(hub_settings, engine, migrated_database, hub, make_tenant):
    tenant = await make_tenant()
    await world_with_controls(tenant, hub_settings, engine)
    app = create_app(hub_settings, engine)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", lifespan="off", access_log=False))
    task = asyncio.create_task(server.serve(sockets=[sock]))
    while not server.started:
        await asyncio.sleep(0.02)
    yield f"http://127.0.0.1:{sock.getsockname()[1]}", tenant
    server.should_exit = True
    await task


async def test_the_scripted_delegated_demonstration(warden, hub, engine, monkeypatch):
    url, tenant = warden
    r = await tenant.client.get("/api/v1/auth/me")
    for k, v in {"WARDEN_URL": url, "WARDEN_ORIGIN": ORIGIN, "ADMIN_USERNAME": tenant.username, "ADMIN_PASSWORD": PASSWORD,
                 "CUSTOMER_USERNAME": "customer_001", "CUSTOMER_PASSWORD": hub.passwords["customer_001"],
                 "ORGANIZATION_SLUG": r.json()["organization"]["slug"]}.items():
        monkeypatch.setenv(k, v)
    spec = importlib.util.spec_from_file_location("delegated_demo", "/demo/delegated_demo.py")
    demo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(demo)
    out = io.StringIO()
    with redirect_stdout(out):
        code = await asyncio.to_thread(demo.main)
    print(out.getvalue())
    assert code == 0, out.getvalue()
    assert hub.passwords["customer_001"] not in out.getvalue() and "wda_" not in out.getvalue() and "wdc_" not in out.getvalue()
    refunds = await hub.sql("select order_id, amount_cents from refunds order by created_at")
    assert [tuple(r) for r in refunds] == [(1042, 2500), (1042, 2000)]  # exactly the two allowed refunds executed
    async with engine.connect() as c:
        rows = (await c.execute(text("select status, count(*) from budget_reservations where organization_id = :o group by 1"), {"o": tenant.org_id})).all()
    assert dict(rows) == {"consumed": 2}
