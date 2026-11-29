"""The Compose frontend never forwards gateway traffic (Specification 08, R14).

Vite's proxy normalizes dot segments, so the gateway stays on the backend origin. These tests send exact raw
request targets over a socket to the running development frontend. Warden adds X-Request-ID to every response
it produces, so its absence proves a request never reached Warden. Run with FRONTEND_URL set, for example:
  docker compose run --rm -e APP_ENV=test -e POSTGRES_DB=warden_test -e FRONTEND_URL=http://frontend:5173 \\
    backend-tools pytest tests/integration/test_frontend_origin.py
"""
import json
import os
import socket
from urllib.parse import urlsplit
import pytest

pytestmark = [pytest.mark.integration,
              pytest.mark.skipif(not os.environ.get("FRONTEND_URL"), reason="needs FRONTEND_URL (the running Compose frontend)")]


def raw_request(method: str, target: str, headers: dict[str, str] | None = None) -> tuple[int, dict[str, str], bytes]:
    url = urlsplit(os.environ["FRONTEND_URL"])
    # Vite only serves its own allowed hosts (DNS-rebinding protection), so present the browser's host.
    lines = [f"{method} {target} HTTP/1.1", f"Host: localhost:{url.port}", "Connection: close",
             "Authorization: Bearer wda_not_a_real_token", *(f"{k}: {v}" for k, v in (headers or {}).items()), "", ""]
    with socket.create_connection((url.hostname, url.port), timeout=10) as s:
        s.sendall("\r\n".join(lines).encode("latin-1"))
        data = b""
        while chunk := s.recv(65536):
            data += chunk
    head, _, body = data.partition(b"\r\n\r\n")
    status_line, *header_lines = head.decode("latin-1").split("\r\n")
    hdrs = {k.strip().lower(): v.strip() for k, v in (h.split(":", 1) for h in header_lines if ":" in h)}
    return int(status_line.split()[1]), hdrs, body


GATEWAY_TARGETS = ["/gateway/merchanthub/products", "/gateway/merchanthub/orders/1042", "/gateway", "//gateway/merchanthub/products",
                   "/%67ateway/merchanthub/products", "/GATEWAY/merchanthub/products"]
SMUGGLING_TARGETS = ["/api/../gateway/merchanthub/products", "/api/%2e%2e/gateway/merchanthub/products",
                     "/api/%2E%2E/gateway/merchanthub/products", "/health/../gateway/merchanthub/products",
                     "/api/v1/../../gateway/merchanthub/products", "/gateway/merchanthub/orders/%2e%2e/products",
                     "/gateway/merchanthub/./products", "/api/v1/agents/%2f..", "/api\\..\\gateway/merchanthub/products",
                     "/x/../gateway/merchanthub/products"]


@pytest.mark.parametrize("method", ["GET", "POST", "DELETE"])
@pytest.mark.parametrize("target", GATEWAY_TARGETS)
def test_gateway_paths_get_the_fixed_response_and_never_reach_warden(method, target):
    status, headers, body = raw_request(method, target)
    assert status == 404 and "x-request-id" not in headers
    error = json.loads(body)["error"]
    assert error["code"] == "not_found" and "backend origin" in error["message"]


@pytest.mark.parametrize("target", SMUGGLING_TARGETS)
def test_ambiguous_paths_are_refused_before_the_proxy(target):
    status, headers, body = raw_request("GET", target)
    assert status in (400, 404) and "x-request-id" not in headers  # never forwarded, never normalized into a gateway call
    assert json.loads(body)["error"]["code"] in ("invalid_path", "not_found")


def test_the_admin_api_is_still_proxied_unchanged():
    status, headers, body = raw_request("GET", "/api/v1/auth/me")
    assert status == 401 and "x-request-id" in headers  # Warden answered (the proxy still works for /api)
    status, headers, _ = raw_request("GET", "/health/live")
    assert status == 200 and "x-request-id" in headers
