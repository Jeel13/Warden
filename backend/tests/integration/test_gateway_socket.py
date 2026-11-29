"""Raw request lines sent over a real socket to a real Uvicorn server, so no client normalizes the path."""

import asyncio
import json
import socket

import pytest
import uvicorn

from app.main import create_app
from tests.integration.gateway_support import UpstreamDouble, build_gateway_world

pytestmark = pytest.mark.integration


@pytest.fixture
async def served(settings, engine, migrated_database, make_tenant):
    world = await build_gateway_world(await make_tenant(), settings)
    double = UpstreamDouble()
    app = create_app(settings, engine, upstream_transport=double.transport())
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", lifespan="off", access_log=False))
    task = asyncio.create_task(server.serve(sockets=[sock]))
    for _ in range(100):
        if server.started:
            break
        await asyncio.sleep(0.02)
    yield port, world, double
    server.should_exit = True
    await task


async def raw_request(port: int, request_line: bytes, token: str) -> tuple[int, dict]:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(request_line + b"\r\nHost: localhost\r\nAuthorization: Bearer " + token.encode() + b"\r\nConnection: close\r\n\r\n")
    await writer.drain()
    data = await reader.read()
    writer.close()
    head, _, body = data.partition(b"\r\n\r\n")
    status = int(head.split(b" ")[1])
    try:
        return status, json.loads(body)
    except ValueError:
        return status, {}


@pytest.mark.parametrize(
    "target",
    [
        b"/gateway/merchanthub/orders%2F1042", b"/gateway/merchanthub/%2e%2e/internal/context/orders/1042",
        b"/gateway/merchanthub/orders/../internal/context/orders/1042", b"/gateway/merchanthub/./products",
        b"/gateway/merchanthub//products", b"/gateway/merchanthub/products/", b"/gateway/merchanthub/orders/%31042",
        b"/gateway/merchanthub/orders\\1042", b"/gateway/merchanthub/pr%6fducts",
    ],
)
async def test_unsafe_paths_over_a_real_socket(served, target):
    port, world, double = served
    status, body = await raw_request(port, b"GET " + target + b" HTTP/1.1", world.tokens["ops"])
    # Uvicorn passes these request lines through unchanged, so Warden itself must reject them.
    assert (status, body["error"]["code"]) == (400, "invalid_path"), (target, status, body)
    assert double.calls == [], target


async def test_a_safe_path_over_a_real_socket_works(served):
    port, world, double = served
    status, body = await raw_request(port, b"GET /gateway/merchanthub/products HTTP/1.1", world.tokens["scout"])
    assert status == 200 and [c.path for c in double.business_calls] == ["/products"]
