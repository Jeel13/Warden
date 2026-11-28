import json
import logging
import uuid

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import BaseModel

from app.core.errors import install_error_handlers
from app.core.logging import JsonFormatter
from app.core.middleware import RequestContextMiddleware


class Item(BaseModel):
    qty: int


def make_app() -> FastAPI:
    app = FastAPI()
    install_error_handlers(app)
    app.add_middleware(RequestContextMiddleware)

    @app.get("/ok")
    async def ok():
        return {"ok": True}

    @app.post("/items")
    async def items(item: Item):
        return item

    @app.get("/boom")
    async def boom():
        raise RuntimeError("secret-internal-detail postgresql://user:pw@host/db")

    return app


@pytest.fixture
async def client():
    transport = ASGITransport(app=make_app(), raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


def assert_envelope(response, status, code):
    assert response.status_code == status
    body = response.json()
    assert set(body) == {"error"}
    assert set(body["error"]) == {"code", "message", "request_id"}
    assert body["error"]["code"] == code
    assert body["error"]["request_id"] == response.headers["x-request-id"]
    uuid.UUID(body["error"]["request_id"])


async def test_response_has_server_generated_request_id(client):
    r = await client.get("/ok")
    assert r.status_code == 200
    uuid.UUID(r.headers["x-request-id"])


async def test_client_supplied_request_id_is_ignored(client):
    r = await client.get("/ok", headers={"X-Request-ID": "attacker-chosen"})
    assert r.headers["x-request-id"] != "attacker-chosen"
    uuid.UUID(r.headers["x-request-id"])


async def test_request_ids_are_unique(client):
    ids = {(await client.get("/ok")).headers["x-request-id"] for _ in range(5)}
    assert len(ids) == 5


async def test_404_envelope(client):
    assert_envelope(await client.get("/missing"), 404, "not_found")


async def test_405_envelope_keeps_allow_header(client):
    r = await client.post("/ok")
    assert_envelope(r, 405, "method_not_allowed")
    assert "GET" in r.headers["allow"]


async def test_validation_envelope_does_not_echo_input(client):
    r = await client.post("/items", json={"qty": "not-a-number-SENTINEL"})
    assert_envelope(r, 422, "validation_error")
    assert "SENTINEL" not in r.text


async def test_unhandled_exception_envelope_hides_details(client):
    r = await client.get("/boom")
    assert_envelope(r, 500, "internal_error")
    assert "secret-internal-detail" not in r.text
    assert "postgresql" not in r.text


async def test_request_log_content(client, caplog):
    with caplog.at_level(logging.INFO, logger="warden.request"):
        r = await client.post(
            "/items?token=QUERYSECRET",
            json={"qty": "BODYSECRET"},
            headers={"Authorization": "Bearer HEADERSECRET"},
        )
    record = next(rec for rec in caplog.records if rec.name == "warden.request")
    line = JsonFormatter().format(record)
    data = json.loads(line)
    assert data["request_id"] == r.headers["x-request-id"]
    assert data["method"] == "POST"
    assert data["path"] == "/items"
    assert data["status"] == 422
    assert isinstance(data["duration_ms"], float)
    for secret in ("QUERYSECRET", "BODYSECRET", "HEADERSECRET"):
        assert secret not in line


async def test_unhandled_exception_log_has_type_only(client, caplog):
    with caplog.at_level(logging.INFO, logger="warden.request"):
        await client.get("/boom")
    lines = [JsonFormatter().format(rec) for rec in caplog.records if rec.name == "warden.request"]
    joined = "\n".join(lines)
    assert "RuntimeError" in joined
    assert "secret-internal-detail" not in joined
    assert "Traceback" not in joined
