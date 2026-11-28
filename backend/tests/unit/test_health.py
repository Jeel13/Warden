import json
import logging

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import load_settings
from app.main import create_app


@pytest.fixture
def unreachable_engine():
    # TEST-NET-1 address (RFC 5737), never routable. The host/user/password below are sentinels.
    engine = create_async_engine(
        "postgresql+psycopg://SENTINELUSER:SENTINELPASS@192.0.2.1:5432/SENTINELDB",
        connect_args={"connect_timeout": 1},
    )
    yield engine


@pytest.fixture
async def client(set_env, unreachable_engine):
    set_env()
    app = create_app(load_settings(), engine=unreachable_engine)
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


async def test_live_needs_no_database(client):
    r = await client.get("/health/live")
    assert r.status_code == 200
    assert r.json() == {"status": "live"}
    assert "x-request-id" in r.headers


async def test_ready_returns_503_envelope_without_details(client, monkeypatch):
    monkeypatch.setattr("app.core.database.READINESS_TIMEOUT_SECONDS", 1)
    r = await client.get("/health/ready")
    assert r.status_code == 503
    body = r.json()
    assert body["error"]["code"] == "dependency_unavailable"
    assert body["error"]["request_id"] == r.headers["x-request-id"]
    for leaked in ("SENTINEL", "192.0.2.1", "psycopg", "postgresql", "Timeout", "Error"):
        assert leaked not in r.text


async def test_ready_is_bounded(client):
    import time

    started = time.perf_counter()
    r = await client.get("/health/ready")
    assert r.status_code == 503
    assert time.perf_counter() - started < 4


async def test_docs_disabled_by_default(client):
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert (await client.get(path)).status_code == 404
