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
    # Exactly the allowed refunds and the one approved refund executed; rejected, expired and invalidated approvals never did.
    assert [tuple(r) for r in refunds] == [(1042, 2500), (1042, 7500), (1042, 2000), (1043, 1000)]
    async with engine.connect() as c:
        rows = (await c.execute(text("select status, count(*) from budget_reservations where organization_id = :o group by 1"), {"o": tenant.org_id})).all()
    assert dict(rows) == {"consumed": 4}  # pending, rejected and invalidated approvals reserved nothing
    async with engine.connect() as c:
        approvals = (await c.execute(text("select status, coalesce(status_reason, ''), count(*) from approvals where organization_id = :o "
                                          "group by 1, 2 order by 1, 2"), {"o": tenant.org_id})).all()
    assert [tuple(a) for a in approvals] == [
        ("executed", "", 1), ("expired", "expired", 1), ("invalidated", "budget_exceeded", 1),
        # A revoked or completed task, and a revoked delegation, all revoke the stored credential first.
        ("invalidated", "credential_revoked", 3), ("invalidated", "policy_changed", 1), ("rejected", "", 1)]


async def test_the_guided_demonstration(warden, hub, engine, monkeypatch):
    """Specification 09: scenarios 1 to 13 over real HTTP against a real Warden and the isolated MerchantHub."""
    url, tenant = warden
    slug = (await tenant.client.get("/api/v1/auth/me")).json()["organization"]["slug"]
    for k, v in {"WARDEN_URL": url, "WEB_URL": url, "PUBLIC_DASHBOARD": ORIGIN, "ORGANIZATION_SLUG": slug, "ADMIN_USERNAME": tenant.username, "ADMIN_PASSWORD": PASSWORD,
                 "CUSTOMER_USERNAME": "customer_001", "CUSTOMER_PASSWORD": hub.passwords["customer_001"]}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr("sys.argv", ["guided_demo.py"])
    spec = importlib.util.spec_from_file_location("guided_demo", "/demo/guided_demo.py")
    demo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(demo)
    out = io.StringIO()
    with redirect_stdout(out):
        code = await asyncio.to_thread(demo.main)
    print(out.getvalue())
    assert code == 0 and "13/13 scenarios passed" in out.getvalue(), out.getvalue()
    assert hub.passwords["customer_001"] not in out.getvalue() and "wda_" not in out.getvalue() and "wdc_" not in out.getvalue()
    refunds = await hub.sql("select order_id, amount_cents from refunds order by created_at")
    assert [tuple(r) for r in refunds] == [(1042, 2500), (1042, 7500)]  # the limit denial and revoked credentials executed nothing
    out = io.StringIO()
    with redirect_stdout(out):  # a second run refuses up front: the order balance no longer allows the scenarios
        code = await asyncio.to_thread(demo.main)
    assert code == 1 and "demo/stack.sh reset" in out.getvalue()
    assert len(await hub.sql("select 1 from refunds")) == 2
