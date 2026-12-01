"""The frontend servers never forward gateway traffic or ambiguous paths (Specifications 08 and 09).

Two servers are checked independently, because protection in one does not imply protection in the other:
- FRONTEND_URL: the Vite development server (http), e.g. http://frontend:5173 in the development project;
- WEB_URL: the production nginx server (https, self-signed), e.g. https://web in the warden-demo project.
Requests are sent as exact raw bytes over a socket. Warden adds X-Request-ID to every response it produces, so
its absence proves a request never reached Warden. Run, for example:
  docker compose run --rm -e APP_ENV=test -e POSTGRES_DB=warden_test -e FRONTEND_URL=http://frontend:5173 \\
    backend-tools pytest tests/integration/test_frontend_origin.py
  demo/stack.sh test-web     (runs this file in the warden-demo project with WEB_URL=https://web)
"""
import json
import os
import socket
import ssl
from urllib.parse import urlsplit
import pytest

SERVERS = [(name, os.environ[var]) for name, var in (("dev", "FRONTEND_URL"), ("production", "WEB_URL")) if os.environ.get(var)]
pytestmark = [pytest.mark.integration, pytest.mark.skipif(not SERVERS, reason="needs FRONTEND_URL and/or WEB_URL")]
server = pytest.mark.parametrize("base", [url for _, url in SERVERS] or ["unset"], ids=[name for name, _ in SERVERS] or ["unset"])


def raw_request(base: str, method: str, target: str, headers: dict[str, str] | None = None) -> tuple[int, dict[str, str], bytes]:
    url = urlsplit(base)
    port = url.port or (443 if url.scheme == "https" else 80)
    # Vite only serves its own allowed hosts (DNS-rebinding protection), so present the browser's host.
    lines = [f"{method} {target} HTTP/1.1", f"Host: localhost:{port}", "Connection: close",
             "Authorization: Bearer wda_not_a_real_token", *(f"{k}: {v}" for k, v in (headers or {}).items()), "", ""]
    sock = socket.create_connection((url.hostname, port), timeout=10)
    if url.scheme == "https":
        ctx = ssl.create_default_context()
        ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE  # the local evaluation certificate is self-signed
        ctx.set_alpn_protocols(["http/1.1"])
        sock = ctx.wrap_socket(sock, server_hostname=url.hostname)
    with sock:
        sock.sendall("\r\n".join(lines).encode("latin-1"))
        data = b""
        while chunk := sock.recv(65536):
            data += chunk
    head, _, body = data.partition(b"\r\n\r\n")
    status_line, *header_lines = head.decode("latin-1").split("\r\n")
    hdrs = {k.strip().lower(): v.strip() for k, v in (h.split(":", 1) for h in header_lines if ":" in h)}
    if hdrs.get("transfer-encoding") == "chunked":
        body = _dechunk(body)
    return int(status_line.split()[1]), hdrs, body


def _dechunk(body: bytes) -> bytes:
    out = b""
    while body:
        size_line, _, rest = body.partition(b"\r\n")
        size = int(size_line.split(b";")[0], 16)
        if size == 0:
            break
        out, body = out + rest[:size], rest[size + 2:]
    return out


GATEWAY_TARGETS = ["/gateway/merchanthub/products", "/gateway/merchanthub/orders/1042", "/gateway", "//gateway/merchanthub/products",
                   "/%67ateway/merchanthub/products", "/GATEWAY/merchanthub/products", "/Gateway/merchanthub/orders/1042/refund"]
SMUGGLING_TARGETS = ["/api/../gateway/merchanthub/products", "/api/%2e%2e/gateway/merchanthub/products",
                     "/api/%2E%2E/gateway/merchanthub/products", "/health/../gateway/merchanthub/products",
                     "/api/v1/../../gateway/merchanthub/products", "/gateway/merchanthub/orders/%2e%2e/products",
                     "/gateway/merchanthub/./products", "/api/v1/agents/%2f..", "/api\\..\\gateway/merchanthub/products",
                     "/x/../gateway/merchanthub/products", "/api/v1/%2e/auth/me", "/api/./v1/auth/me", "/api/v1/auth/me/..",
                     "/api%2fv1/auth/me", "/api/v1/auth%5cme", "/api/v1/auth/me%00", "/./api/v1/auth/me"]


@server
@pytest.mark.parametrize("method", ["GET", "POST", "DELETE"])
@pytest.mark.parametrize("target", GATEWAY_TARGETS)
def test_gateway_paths_get_the_fixed_response_and_never_reach_warden(base, method, target):
    status, headers, body = raw_request(base, method, target)
    assert status == 404 and "x-request-id" not in headers
    error = json.loads(body)["error"]
    assert error["code"] == "not_found" and "backend origin" in error["message"]


@server
@pytest.mark.parametrize("target", SMUGGLING_TARGETS)
def test_ambiguous_paths_are_refused_before_the_proxy(base, target):
    status, headers, body = raw_request(base, "GET", target)
    assert status in (400, 404) and "x-request-id" not in headers  # never forwarded, never normalized into another route
    if headers.get("content-type", "").startswith("application/json"):
        assert json.loads(body)["error"]["code"] in ("invalid_path", "not_found")
    else:
        assert status == 400  # the server's own built-in rejection (nginx refuses %00 itself)


@server
def test_the_admin_api_and_health_are_proxied_unchanged(base):
    status, headers, body = raw_request(base, "GET", "/api/v1/auth/me")
    assert status == 401 and "x-request-id" in headers and json.loads(body)["error"]["code"] == "unauthorized"
    status, headers, _ = raw_request(base, "GET", "/health/live")
    assert status == 200 and "x-request-id" in headers


@server
def test_mutations_still_need_an_allowed_origin(base):
    status, headers, _ = raw_request(base, "POST", "/api/v1/auth/logout", {"Origin": "https://evil.example", "Content-Length": "0"})
    assert status in (401, 403) and "x-request-id" in headers  # Warden decided; the frontend did not bypass it


def _production():
    url = next((u for n, u in SERVERS if n == "production"), None)
    if url is None:
        pytest.skip("needs WEB_URL (the production frontend)")
    return url


@pytest.mark.parametrize("target", ["/", "/agents", "/requests/00000000-0000-4000-8000-000000000000", "/consent/abc", "/customer"])
def test_production_deep_links_fall_back_to_the_app(target):
    status, headers, body = raw_request(_production(), "GET", target)
    assert status == 200 and b'<div id="root">' in body and "x-request-id" not in headers
    assert headers.get("cache-control") == "no-cache"


def test_production_security_headers_and_assets():
    status, headers, body = raw_request(_production(), "GET", "/")
    csp = headers["content-security-policy"]
    assert "default-src 'self'" in csp and "script-src 'self'" in csp and "frame-ancestors 'none'" in csp
    assert headers["x-content-type-options"] == "nosniff" and headers["referrer-policy"] == "no-referrer"
    assert "strict-transport-security" in headers and headers.get("server") == "nginx"  # no version
    asset = body.decode().split('src="', 1)[1].split('"', 1)[0]
    status, headers, _ = raw_request(_production(), "GET", asset)
    assert status == 200 and "immutable" in headers["cache-control"]
    assert raw_request(_production(), "GET", "/assets/missing.js")[0] == 404


def test_production_rejects_oversized_bodies_before_the_backend():
    status, headers, _ = raw_request(_production(), "POST", "/api/v1/auth/login", {"Content-Length": str(70 * 1024), "Content-Type": "application/json"})
    assert status == 413 and "x-request-id" not in headers
