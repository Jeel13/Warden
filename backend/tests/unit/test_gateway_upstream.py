"""The upstream client against a real local socket server, so redirects, resets and timeouts are real."""

import asyncio
import gzip
import json

import pytest

from app.gateway.upstream import UpstreamClient, UpstreamInvalid, UpstreamNotSent, UpstreamUnknown

SEEN: list[dict] = []


async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        head = await reader.readuntil(b"\r\n\r\n")
        lines = head.decode().split("\r\n")
        method, path, _ = lines[0].split(" ")
        headers = {k.lower(): v for k, v in (l.split(": ", 1) for l in lines[1:] if ": " in l)}
        body = await reader.readexactly(int(headers.get("content-length", 0)))
        SEEN.append({"method": method, "path": path, "headers": headers, "body": body})

        def reply(status=200, ctype="application/json", payload=b"{}", extra=""):
            writer.write(f"HTTP/1.1 {status} X\r\nContent-Type: {ctype}\r\nContent-Length: {len(payload)}\r\n{extra}Connection: close\r\n\r\n".encode() + payload)

        if path == "/ok":
            reply(payload=json.dumps({"ok": True, "echo": body.decode()}).encode())
        elif path == "/redirect":
            reply(302, extra="Location: http://127.0.0.1:1/elsewhere\r\n")
        elif path == "/big":
            reply(payload=b'{"x": "' + b"a" * 70000 + b'"}')
        elif path == "/huge-declared":
            writer.write(b"HTTP/1.1 200 X\r\nContent-Type: application/json\r\nContent-Length: 99999999\r\n\r\n{")
        elif path == "/slow":
            await asyncio.sleep(5)
            reply()
        elif path == "/reset":
            writer.close()
            return
        elif path == "/badjson":
            reply(payload=b"{not json")
        elif path == "/dupkeys":
            reply(payload=b'{"a": 1, "a": 2}')
        elif path == "/text":
            reply(ctype="text/plain", payload=b"hello")
        elif path == "/gzip":
            reply(payload=gzip.compress(b"{}"), extra="Content-Encoding: gzip\r\n")
        elif path == "/empty204":
            writer.write(b"HTTP/1.1 204 X\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        elif path == "/empty200":
            reply(payload=b"")
        elif path == "/error500":
            reply(500, payload=b'{"error": "boom"}')
        elif path == "/headers":
            reply(payload=json.dumps(headers).encode())
        else:
            reply(404, payload=b'{"error": "nf"}')
        await writer.drain()
    except Exception:
        pass
    finally:
        try:
            writer.close()
        except Exception:
            pass


@pytest.fixture
async def server():
    SEEN.clear()
    srv = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = srv.sockets[0].getsockname()[1]
    yield f"http://127.0.0.1:{port}"
    srv.close()
    await srv.wait_closed()


@pytest.fixture
async def client():
    c = UpstreamClient()
    yield c
    await c.aclose()


async def call(client, base, path, method="GET", content=None, timeout=1.0, headers=None, **kw):
    return await client.request(method, base + path, headers or {"Accept": "application/json"}, content, timeout_seconds=timeout, **kw)


async def test_success_returns_status_and_exact_body(client, server):
    r = await call(client, server, "/ok", "POST", b'{"a":1}')
    assert r.status == 200 and json.loads(r.body) == {"ok": True, "echo": '{"a":1}'}
    assert 404 == (await call(client, server, "/missing")).status  # 4xx and 5xx responses pass through
    assert 500 == (await call(client, server, "/error500")).status


async def test_redirects_are_never_followed(client, server):
    with pytest.raises(UpstreamInvalid) as info:
        await call(client, server, "/redirect")
    assert (info.value.status, info.value.reason) == (302, "redirect")
    assert [s["path"] for s in SEEN] == ["/redirect"]  # the Location target was never contacted


@pytest.mark.parametrize(
    "path,reason",
    [("/big", "too_large"), ("/huge-declared", "too_large"), ("/badjson", "json"), ("/dupkeys", "json"),
     ("/text", "content_type"), ("/gzip", "content_encoding"), ("/empty200", "json")],
)
async def test_unacceptable_responses_are_rejected(client, server, path, reason):
    with pytest.raises(UpstreamInvalid) as info:
        await call(client, server, path)
    assert info.value.reason == reason and info.value.status == 200


async def test_empty_204_is_accepted(client, server):
    r = await call(client, server, "/empty204", "DELETE")
    assert (r.status, r.body) == (204, b"")


async def test_response_size_limit_is_configurable(client, server):
    with pytest.raises(UpstreamInvalid):
        await call(client, server, "/ok", "POST", b"x" * 200, max_bytes=50)


async def test_connection_refused_means_nothing_was_sent(client):
    with pytest.raises(UpstreamNotSent):
        await call(client, "http://127.0.0.1:1", "/ok")


async def test_timeout_after_sending_is_unknown_not_a_failure(client, server):
    with pytest.raises(UpstreamUnknown):
        await call(client, server, "/slow", "POST", b"{}", timeout=0.3)
    assert SEEN and SEEN[0]["path"] == "/slow"  # the request did reach the server: it must not be reported as unexecuted


async def test_connection_reset_after_sending_is_unknown(client, server):
    with pytest.raises(UpstreamUnknown):
        await call(client, server, "/reset", "POST", b"{}")


async def test_requests_are_never_retried(client, server):
    for path in ("/reset", "/slow"):
        SEEN.clear()
        with pytest.raises(UpstreamUnknown):
            await call(client, server, path, "POST", b"{}", timeout=0.3)
        await asyncio.sleep(0.05)
        assert len(SEEN) == 1


async def test_environment_proxies_are_ignored(client, server, monkeypatch):
    for var in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy", "HTTPS_PROXY", "https_proxy"):
        monkeypatch.setenv(var, "http://127.0.0.1:1")  # a closed port: any use of it would fail
    monkeypatch.setenv("NO_PROXY", "")
    fresh = UpstreamClient()
    try:
        assert (await call(fresh, server, "/ok")).status == 200
    finally:
        await fresh.aclose()


async def test_only_the_headers_given_are_sent(client, server):
    r = await call(client, server, "/headers", headers={"Authorization": "Bearer X", "Accept": "application/json"})
    seen = json.loads(r.body)
    assert seen["authorization"] == "Bearer X"
    assert not {"cookie", "x-forwarded-for", "proxy-authorization"} & set(seen)
