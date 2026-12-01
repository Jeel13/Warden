"""Public ingress verification for the hosted judge demonstration (Specification 10). Standard library only.

Raw TLS sockets (no client-side normalization of paths or headers) against the public server, verifying the
certificate like a browser. Run it from outside the server against the real domain, or locally against the
rehearsal (with --connect and the rehearsal CA).

  python3 verify_ingress.py --domain demo.example.com                                   # the real deployment
  python3 verify_ingress.py --domain warden.test --connect 127.0.0.1:18443 \\
      --http-connect 127.0.0.1:18080 --ca deploy/hosted/rehearsal-ca.pem --hsts 300    # the local rehearsal
Options:
  --access-code-file F   also run the session checks: concurrent acquisition, all 12 steps with the real customer
                         consent, a client disconnect mid-step, cleanup and suspension, a second fresh session,
                         and the acquisition rate limit (run when no judge is using the demonstration)
  --expect-closed H:P    a port that must not accept connections from here (repeatable), e.g. <ip>:8443, <ip>:5432
Prints PASS/FAIL lines only; never prints cookies, codes or passwords."""
import argparse
import concurrent.futures
import json
import re
import socket
import ssl
import sys
import time
import uuid

UUID = "3f0c9a52-7c1e-4b8a-9d55-2a1e0c4b7f10"
SECRET_PATTERNS = re.compile(r"wd[avsc]_[A-Za-z0-9_-]{20,}|wcs_[A-Za-z0-9_-]{20,}|\$argon2|scrypt\$")
results: list[tuple[bool, str, str]] = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    results.append((bool(ok), name, detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}{f'  ({detail})' if detail and not ok else ''}", flush=True)
    return ok


class Closed(Exception):
    """The server closed the connection or refused the TLS handshake without an HTTP response."""


class Ingress:
    def __init__(self, a) -> None:
        self.domain = a.domain
        host, _, port = (a.connect or f"{a.domain}:443").rpartition(":")
        self.addr = (host, int(port))
        host, _, port = (a.http_connect or f"{a.domain}:80").rpartition(":")
        self.http_addr = (host, int(port))
        self.ctx = ssl.create_default_context(cafile=a.ca) if a.ca else ssl.create_default_context()
        self.bodies: list[str] = []

    def raw(self, data: bytes, *, sni: str | None = "", tls: bool = True, close_after_send: bool = False, timeout: float = 15,
            linger: float = 0.0):
        sni = self.domain if sni == "" else sni
        sock = socket.create_connection(self.addr if tls else self.http_addr, timeout=timeout)
        try:
            if tls:
                ctx = self.ctx
                if sni is None or sni != self.domain:
                    ctx = ssl.create_default_context()
                    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
                try:
                    sock = ctx.wrap_socket(sock, server_hostname=sni)
                except (ssl.SSLError, OSError) as exc:
                    raise Closed(f"tls: {type(exc).__name__}") from None
            sock.sendall(data)
            if close_after_send:
                time.sleep(linger)  # long enough for the request to reach Warden, then the client goes away
                return None
            chunks = []
            while True:
                try:
                    chunk = sock.recv(65536)
                except (ssl.SSLError, ConnectionResetError):
                    break
                if not chunk:
                    break
                chunks.append(chunk)
        finally:
            sock.close()
        raw = b"".join(chunks)
        if not raw:
            raise Closed("no response")
        head, _, body = raw.partition(b"\r\n\r\n")
        lines = head.decode("latin-1").split("\r\n")
        status = int(lines[0].split()[1])
        headers: dict[str, list[str]] = {}
        for line in lines[1:]:
            k, _, v = line.partition(":")
            headers.setdefault(k.strip().lower(), []).append(v.strip())
        if "chunked" in ",".join(headers.get("transfer-encoding", [])):
            body = dechunk(body)
        text = body.decode("utf-8", "replace")
        self.bodies.append(text)
        return status, headers, text

    def request(self, method: str, target: str, *, host: str | None = None, headers: dict | None = None, body: bytes | None = None,
                tls: bool = True, sni: str | None = "", close_after_send: bool = False, linger: float = 0.0):
        h = {"Host": host or self.domain, "Connection": "close", "User-Agent": "warden-verify"}
        h.update(headers or {})
        if body is not None:
            h["Content-Length"] = str(len(body))
        data = f"{method} {target} HTTP/1.1\r\n".encode() + "".join(f"{k}: {v}\r\n" for k, v in h.items()).encode() + b"\r\n" + (body or b"")
        return self.raw(data, tls=tls, sni=sni, close_after_send=close_after_send, linger=linger)


def dechunk(body: bytes) -> bytes:
    out = b""
    while body:
        size, _, rest = body.partition(b"\r\n")
        n = int(size.split(b";")[0] or b"0", 16)
        if n == 0:
            break
        out, body = out + rest[:n], rest[n + 2:]
    return out


def from_backend(text: str) -> bool:
    """Warden's own responses carry a request_id; nginx's fixed responses do not."""
    try:
        body = json.loads(text)
    except ValueError:
        return False
    return isinstance(body, dict) and ("request_id" in (body.get("error") or {}) or "error" not in body)


# ------------------------------------------------------------------ static checks
def tls_and_hosts(ing: Ingress, hsts: int) -> None:
    status, headers, text = ing.request("GET", "/playground")
    check("TLS certificate verifies for the exact domain; /playground is served", status == 200 and "<div id=\"root\">" in text)
    hsts_header = (headers.get("strict-transport-security") or [""])[0]
    check(f"HSTS max-age={hsts}", hsts_header == f"max-age={hsts}", hsts_header)
    csp = (headers.get("content-security-policy") or [""])[0]
    check("security headers", "frame-ancestors 'none'" in csp and "default-src 'self'" in csp
          and headers.get("x-content-type-options") == ["nosniff"] and headers.get("x-frame-options") == ["DENY"]
          and headers.get("referrer-policy") == ["no-referrer"] and "cross-origin-opener-policy" in headers, csp)
    check("no server version disclosed", all(not re.search(r"\d", v) for v in headers.get("server", [])), str(headers.get("server")))
    for sni in ("other.example", None):
        try:
            ing.request("GET", "/playground", sni=sni)
            check(f"unknown SNI {sni!r} is refused at the handshake", False, "responded")
        except Closed:
            check(f"unknown SNI {sni!r} is refused at the handshake", True)
    for host in ("other.example", "127.0.0.1", "127.0.0.1:8443", f"{ing.domain}.evil.example"):
        try:
            status, _, _ = ing.request("GET", "/playground", host=host)
            check(f"Host {host!r} with the right SNI is refused", False, f"status {status}")
        except Closed:
            check(f"Host {host!r} with the right SNI is refused", True)
    try:
        status, _, _ = ing.raw(f"GET https://other.example/api/v1/auth/login HTTP/1.1\r\nHost: {ing.domain}\r\nConnection: close\r\n\r\n".encode())
        check("absolute-form target naming another host is refused", False, f"status {status}")
    except Closed:
        check("absolute-form target naming another host is refused", True)
    # Port 80: ACME only, otherwise a redirect to the exact https origin; unknown hosts closed.
    status, headers, _ = ing.request("GET", "/playground", tls=False)
    check("http redirects to https on the exact domain", status == 301 and headers.get("location") == [f"https://{ing.domain}/playground"],
          str(headers.get("location")))
    status, headers, _ = ing.request("GET", "/.well-known/acme-challenge/not-a-token", tls=False)
    check("ACME challenge path is served on http (404 for an unknown token, not a redirect)", status == 404)
    try:
        ing.request("GET", "/", tls=False, host="other.example")
        check("http with an unknown Host is closed", False)
    except Closed:
        check("http with an unknown Host is closed", True)


ALLOWED = [  # method, path, body, expected status from the backend (no visitor session)
    ("GET", "/api/v1/demo/availability", None, 200),
    ("GET", "/api/v1/demo/session", None, 401),
    ("POST", "/api/v1/demo/session", b'{"access_code":"definitely-not-the-code"}', 403),  # no Origin: refused by the backend
    ("POST", "/api/v1/demo/session/end", b"", 401),
    ("POST", "/api/v1/demo/steps/scout_inventory", b"", 401),
    ("POST", f"/api/v1/demo/approvals/{UUID}/approve", b"", 401),
    ("POST", f"/api/v1/demo/approvals/{UUID}/reject", b"", 401),
    ("GET", f"/api/v1/demo/approvals/{UUID}", None, 401),
    ("GET", "/api/v1/demo/requests", None, 401),
    ("GET", f"/api/v1/demo/requests/{UUID}", None, 401),
    ("GET", "/api/v1/demo/delegation", None, 401),
    ("GET", "/api/v1/demo/audit", None, 401),
    ("POST", "/api/v1/customer/login", b"{}", 403),  # no Origin
    ("GET", f"/api/v1/customer/consents/{UUID}", None, 401),
    ("POST", f"/api/v1/customer/consents/{UUID}/approve", b"{}", 401),
    ("POST", f"/api/v1/customer/consents/{UUID}/reject", b"{}", 401),
    ("GET", "/health/ready", None, 200),
]
FORBIDDEN = [  # never reachable publicly: nginx answers itself (no request_id)
    ("POST", "/api/v1/auth/login"), ("GET", "/api/v1/auth/me"), ("POST", "/api/v1/auth/logout"), ("GET", "/api/v1/agents"),
    ("POST", "/api/v1/agents"), ("GET", "/api/v1/services"), ("GET", "/api/v1/policies"), ("GET", "/api/v1/approvals"),
    ("POST", f"/api/v1/approvals/{UUID}/approve"), ("GET", "/api/v1/gateway-requests"), ("GET", "/api/v1/dashboard/summary"),
    ("GET", "/api/v1/audit-events"), ("GET", "/api/v1/delegations"), ("POST", f"/api/v1/delegations/{UUID}/revoke"),
    ("GET", "/api/v1/task-grants"), ("GET", "/api/v1/customer/session"), ("POST", "/api/v1/customer/logout"),
    ("GET", "/api/v1/customer/delegations"), ("POST", f"/api/v1/customer/delegations/{UUID}/revoke"),
    ("POST", "/api/v1/agent/delegation-requests"), ("POST", "/api/v1/agent/task-grants"), ("GET", f"/api/v1/agent/approvals/{UUID}"),
    ("GET", "/gateway/merchanthub/products"), ("POST", "/gateway/merchanthub/orders/1/refund"), ("GET", "/GATEWAY/merchanthub/products"),
    ("GET", "/api/gateway/merchanthub/products"), ("POST", "/internal/demo-fixtures/d12345678"), ("GET", "/internal/context/orders/1"),
    ("GET", "/docs"), ("GET", "/redoc"), ("GET", "/openapi.json"), ("GET", "/health/live"), ("GET", "/health"),
    ("GET", "/customer"), ("GET", "/requests"), ("GET", "/agents"), ("GET", "/approvals"), ("GET", "/login"),
    ("GET", "/api/v1/demo"), ("GET", "/api/v1/demo/"), ("GET", "/api/v1/demo/steps/scout_inventory"),
    ("GET", "/api/v1/demo/steps/SCOUT"), ("POST", "/api/v1/demo/approvals/not-a-uuid/approve"), ("GET", "/consent/not-a-uuid"),
    ("GET", "//api/v1/auth/login"), ("POST", "//api/v1/auth/login"), ("GET", "/api//v1/agents"), ("GET", "/index.html"),
    ("DELETE", "/api/v1/demo/session"), ("PUT", "/api/v1/demo/session"), ("PATCH", "/api/v1/demo/session"),
    ("OPTIONS", "/api/v1/demo/session"), ("TRACE", "/playground"),
]
AMBIGUOUS = ["/api/v1/demo/../auth/login", "/api/v1/demo/%2e%2e/auth/login", "/%2e%2e/api/v1/auth/login", "/api/v1/demo/availability%2f..",
             "/gateway%2fmerchanthub/products", "/api/v1/demo/%2E%2E/%2E%2E/auth/me", "/api\\v1\\auth\\login", "/api/v1/demo/availability%00",
             "/playground/./", "/api/v1/demo/./availability", "/./api/v1/auth/login", "/api/v1/demo/availability?x=1", "/playground?redirect=//evil",
             # the Specification 09 proxy-smuggling cases (tests/integration/test_frontend_origin.py), against this ingress
             "/api/../gateway/merchanthub/products", "/api/%2e%2e/gateway/merchanthub/products", "/api/%2E%2E/gateway/merchanthub/products",
             "/health/../gateway/merchanthub/products", "/api/v1/../../gateway/merchanthub/products",
             "/gateway/merchanthub/orders/%2e%2e/products", "/gateway/merchanthub/./products", "/api/v1/agents/%2f..",
             "/api\\..\\gateway/merchanthub/products", "/x/../gateway/merchanthub/products", "/api/v1/%2e/auth/me", "/api/./v1/auth/me",
             "/api/v1/auth/me/..", "/api%2fv1/auth/me", "/api/v1/auth%5cme", "/api/v1/auth/me%00", "/./api/v1/auth/me",
             "/api/v1/demo/steps/../../auth/login", "/api/v1/demo/steps/%2e%2e%2f%2e%2e%2fauth%2flogin"]
GATEWAY_TARGETS = ["/gateway/merchanthub/products", "/gateway/merchanthub/orders/1042", "/gateway", "//gateway/merchanthub/products",
                   "/%67ateway/merchanthub/products", "/GATEWAY/merchanthub/products", "/Gateway/merchanthub/orders/1042/refund"]


def allowlist(ing: Ingress) -> None:
    for method, path, body, expected in ALLOWED:
        status, _, text = ing.request(method, path, body=body, headers={"Content-Type": "application/json"} if body is not None else None)
        check(f"allowed: {method} {path} reaches Warden", status == expected and from_backend(text), f"status {status}")
    status, headers, _ = ing.request("GET", "/")
    check("GET / redirects to /playground", status == 302 and headers.get("location", [""])[0].endswith("/playground"))
    status, _, text = ing.request("GET", f"/consent/{UUID}")
    check("consent page is served for a consent ID", status == 200 and "<div id=\"root\">" in text)
    asset = re.search(r'/assets/[A-Za-z0-9_.-]+\.js', ing.request("GET", "/playground")[2])
    status, headers, _ = ing.request("GET", asset.group(0)) if asset else (0, {}, "")
    check("built assets are served and cached immutably", status == 200 and "immutable" in ",".join(headers.get("cache-control", [])))
    status, _, text = ing.request("GET", "/health/ready")
    check("readiness discloses only its status", json.loads(text) == {"status": "ready"}, text[:100])
    for method, path in FORBIDDEN:
        status, _, text = ing.request(method, path, body=b"{}" if method in ("POST", "PUT", "PATCH") else None)
        check(f"not public: {method} {path}", status in (403, 404, 405) and not from_backend(text), f"status {status}")
    spoof = {"X-Forwarded-For": "127.0.0.1", "X-Real-IP": "127.0.0.1", "X-Forwarded-Host": "127.0.0.1:8443", "Forwarded": "for=127.0.0.1",
             "X-Original-URL": "/api/v1/auth/login", "X-Rewrite-URL": "/api/v1/auth/login"}
    status, _, text = ing.request("POST", "/api/v1/auth/login", headers={**spoof, "Content-Type": "application/json"}, body=b"{}")
    check("spoofed forwarding headers do not open administrator sign-in", status == 404 and not from_backend(text), f"status {status}")
    status, _, text = ing.request("GET", "/playground", headers=spoof)
    status2, _, text2 = ing.request("GET", "/api/v1/agents", headers=spoof)
    check("spoofed forwarding headers do not open management APIs", status2 == 404 and not from_backend(text2), f"status {status2}")
    status, _, text = ing.request("POST", "/api/v1/auth/login", host=f"{ing.domain}:8443", body=b"{}")
    check("a Host naming the owner port does not select the owner listener", status == 404 and not from_backend(text), f"status {status}")
    for path in AMBIGUOUS:
        try:
            status, _, text = ing.request("GET", path)
        except Closed:
            status, text = 0, ""
        check(f"ambiguous or query target refused: {path}", status == 400 and not from_backend(text), f"status {status}")
    for path in GATEWAY_TARGETS:
        status, _, text = ing.request("GET", path)
        check(f"the gateway is not public: {path}", status in (400, 404) and not from_backend(text), f"status {status}")
    status, _, _ = ing.request("POST", "/api/v1/demo/session", body=b"x" * 20000, headers={"Content-Type": "application/json"})
    check("request bodies above 16 KiB are refused", status == 413, f"status {status}")
    for text in ing.bodies:
        if SECRET_PATTERNS.search(text):
            check("no credential-shaped values in any public response", False)
            break
    else:
        check("no credential-shaped values in any public response", True)


def closed_ports(targets: list[str]) -> None:
    for target in targets:
        host, _, port = target.rpartition(":")
        try:
            socket.create_connection((host, int(port)), timeout=5).close()
            check(f"port {target} is closed from here", False, "connected")
        except OSError:
            check(f"port {target} is closed from here", True)


# ------------------------------------------------------------------ session checks (real visitor flows)
class Browser:
    """A visitor (or customer) browser: cookies, the CSRF token from memory and the exact Origin."""

    def __init__(self, ing: Ingress) -> None:
        self.ing, self.cookies, self.csrf = ing, {}, None

    def call(self, method: str, path: str, body=None, *, close_after_send: bool = False, linger: float = 0.0):
        headers = {"Origin": f"https://{self.ing.domain}", "Content-Type": "application/json"}
        if self.cookies:
            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
        if self.csrf and method != "GET":
            headers["X-CSRF-Token"] = self.csrf
        data = json.dumps(body).encode() if body is not None else (b"" if method != "GET" else None)
        for attempt in range(8):
            time.sleep(0.05)  # roughly a person's pace, not a load test
            r = self.ing.request(method, path, headers=headers, body=data, close_after_send=close_after_send, linger=linger)
            if r is None:
                return None
            status, h, text = r
            # Only the proxy's own 429 (never forwarded to Warden, so nothing ran) is retried, and never for acquisition.
            if status != 429 or from_backend(text) or path == "/api/v1/demo/session" and method == "POST":
                break
            time.sleep(2)
        for c in h.get("set-cookie", []):
            name, _, rest = c.partition("=")
            value = rest.split(";")[0]
            if value:
                self.cookies[name] = value
            else:
                self.cookies.pop(name, None)
        try:
            return status, json.loads(text) if text else None, h
        except ValueError:
            return status, None, h


def drive(ing: Ingress, v: Browser, upto: str, decide: bool = True) -> dict:
    """Runs the steps up to `upto` like the playground does, with the customer's consent on the public consent API."""
    order = ["scout_inventory", "scout_revenue", "request_delegation", "complete_delegation", "own_order", "other_order",
             "refund_small", "refund_review_approve", "refund_review_reject", "refund_over_limit", "revoke_delegation", "use_revoked"]
    decisions = {"refund_review_approve": "approve", "refund_review_reject": "reject"}
    last = {}
    done = {x["id"] for x in v.call("GET", "/api/v1/demo/session")[1]["steps"] if x["state"] == "done"}
    for name in order[: order.index(upto) + 1]:
        if name in done:
            continue
        if name == "complete_delegation":
            view = v.call("GET", "/api/v1/demo/session")[1]
            consent_id = view["consent_path"].rsplit("/", 1)[1]
            customer = Browser(ing)
            s, login, _ = customer.call("POST", "/api/v1/customer/login", {"consent_session_id": consent_id, **_creds(view)})
            assert s == 200, s
            customer.csrf = login["csrf_token"]
            s, consent, _ = customer.call("GET", f"/api/v1/customer/consents/{consent_id}")
            assert s == 200, s
            s, _, _ = customer.call("POST", f"/api/v1/customer/consents/{consent_id}/approve", {"scope_hash": consent["scope_hash"]})
            assert s == 200, s
        s, body, _ = v.call("POST", f"/api/v1/demo/steps/{name}")
        assert s == 200, (name, s, body)
        if body["state"] == "awaiting_decision" and decide:
            s, body, _ = v.call("POST", f"/api/v1/demo/approvals/{body['approval_id']}/{decisions[name]}")
            assert s == 200, (name, s)
        last[name] = body
    return last


def _creds(view: dict) -> dict:
    return {"username": view["customer"]["username"], "password": view["customer"]["password"]}


def sessions(ing: Ingress, code: str) -> None:
    s, avail, _ = Browser(ing).call("GET", "/api/v1/demo/availability")
    if not check("the slot is free before the session checks", s == 200 and avail["available"]):
        return
    visitors = [Browser(ing) for _ in range(4)]
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        answers = list(pool.map(lambda b: b.call("POST", "/api/v1/demo/session", {"access_code": code}), visitors))
    winners = [b for b, r in zip(visitors, answers) if r[0] == 201]
    check("concurrent acquisition through the proxy: exactly one session", len(winners) == 1
          and all(r[0] in (409, 429) for r in answers if r[0] != 201), str(sorted(r[0] for r in answers)))
    if len(winners) != 1:
        return
    v = winners[0]
    s, view, headers = answers[visitors.index(v)]
    v.csrf = view["csrf_token"]
    cookie = next((c for c in headers.get("set-cookie", []) if c.startswith("__Host-warden_demo=")), "")
    check("visitor cookie is __Host-, Secure, HttpOnly, SameSite=Strict, Path=/",
          all(x in cookie.lower() for x in ("secure", "httponly", "samesite=strict", "path=/")) and "domain=" not in cookie.lower())
    s, body, _ = Browser(ing).call("POST", "/api/v1/demo/session", {"access_code": code})
    check("a second visitor is told the slot is busy", s == 409 and body["error"]["code"] == "demo_busy")
    forged = Browser(ing)
    forged.cookies, forged.csrf = dict(v.cookies), "0" * 64
    s, _, _ = forged.call("POST", "/api/v1/demo/steps/scout_inventory")
    check("a wrong CSRF token is refused", s == 403)
    s, _, _ = v.ing.request("POST", "/api/v1/demo/steps/scout_inventory", headers={
        "Origin": "https://evil.example", "Cookie": f"__Host-warden_demo={v.cookies['__Host-warden_demo']}", "X-CSRF-Token": v.csrf}, body=b"")
    check("a foreign Origin is refused", s == 403)
    try:
        drive(ing, v, "other_order")
        check("steps 1 to 6 with the real customer consent", True)
        # A real client disconnect: the request is sent and the connection closed before any response.
        v.call("POST", "/api/v1/demo/steps/refund_small", close_after_send=True, linger=0.1)
        state = "running"
        for _ in range(60):
            time.sleep(0.5)
            step = next(x for x in v.call("GET", "/api/v1/demo/session")[1]["steps"] if x["id"] == "refund_small")
            state = step["state"]
            if state not in ("running",):
                break
        if state == "ready":  # the server saw the disconnect before starting: nothing ran; run it now
            v.call("POST", "/api/v1/demo/steps/refund_small")
        s, again, _ = v.call("POST", "/api/v1/demo/steps/refund_small")
        refunds = [x for x in v.call("GET", "/api/v1/demo/requests")[1] if x["operation_id"] == "orders.refund"]
        check(f"client disconnect mid-step: reconnecting shows one execution ({'ran after the disconnect' if state == 'done' else 'not started'})",
              again["replayed"] is True and again["state"] == "done" and len(refunds) == 1, f"{state}, {len(refunds)} refund requests")
        last = drive(ing, v, "use_revoked")
        s, view, _ = v.call("GET", "/api/v1/demo/session")
        check("all 12 steps complete through public ingress", s == 200 and view["completed"] is True)
        check("revoked credentials are refused", [c["status"] for c in last["use_revoked"]["calls"]] == [401, 401])
        listed = v.call("GET", "/api/v1/demo/requests")[1]
        s, detail, _ = v.call("GET", f"/api/v1/demo/requests/{listed[0]['id']}")
        check("the session-scoped inspector works", s == 200 and detail["trace"] is not None)
        old_creds, old_consent = _creds(view), view["consent_path"].rsplit("/", 1)[1]
        old_requests = [x["id"] for x in listed]
        old_approvals = [x["approval_id"] for x in view["steps"] if x.get("approval_id")]
    finally:
        s, _, _ = v.call("POST", "/api/v1/demo/session/end")
        check("ending the session", s == 204)
    s, _, _ = v.call("GET", "/api/v1/demo/session")
    check("the ended session's cookie no longer works", s == 401)
    s, _, _ = Browser(ing).call("POST", "/api/v1/customer/login", {"consent_session_id": old_consent, **old_creds})
    check("the ended session's fictional customer is suspended", s == 401)
    second = Browser(ing)
    s, view, _ = second.call("POST", "/api/v1/demo/session", {"access_code": code})
    if s == 429 and not (view or {}).get("error", {}).get("request_id"):  # the proxy's 5-per-minute allowance: wait for it
        time.sleep(20)
        s, view, _ = second.call("POST", "/api/v1/demo/session", {"access_code": code})
    if check("a fresh session after cleanup", s == 201):
        second.csrf = view["csrf_token"]
        try:
            check("it has new fixtures", view["customer"]["username"] != old_creds["username"])
            denied = [second.call("GET", f"/api/v1/demo/requests/{i}")[0] for i in old_requests[:5]]
            denied += [second.call("GET", f"/api/v1/demo/approvals/{i}")[0] for i in old_approvals]
            denied += [second.call("POST", f"/api/v1/demo/approvals/{i}/approve")[0] for i in old_approvals]
            listed_now = second.call("GET", "/api/v1/demo/requests")[1]
            audit_now = json.dumps(second.call("GET", "/api/v1/demo/audit")[1])
            check("the previous session's requests and approvals are refused by ID in the next session",
                  denied and all(x == 404 for x in denied) and listed_now == [] and not any(i in audit_now for i in old_requests + old_approvals),
                  str(denied))
            drive(ing, second, "own_order")
            check("the next visitor's consent and owned-order access work", True)
        finally:
            second.call("POST", "/api/v1/demo/session/end")
    # Last: it slows further acquisitions from this address for a minute.
    codes = [Browser(ing).call("POST", "/api/v1/demo/session", {"access_code": "wrong-" + uuid.uuid4().hex[:12]})[0] for _ in range(12)]
    check("access-code attempts are rate limited by the proxy", 429 in codes and codes.count(401) <= 6, str(codes))


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--domain", required=True)
    p.add_argument("--connect")
    p.add_argument("--http-connect")
    p.add_argument("--ca")
    p.add_argument("--hsts", type=int, default=15552000)
    p.add_argument("--access-code-file")
    p.add_argument("--expect-closed", action="append", default=[])
    a = p.parse_args()
    ing = Ingress(a)
    tls_and_hosts(ing, a.hsts)
    allowlist(ing)
    closed_ports(a.expect_closed)
    if a.access_code_file:
        sessions(ing, open(a.access_code_file).read().strip())
        for text in ing.bodies:
            if SECRET_PATTERNS.search(text):
                check("no credential-shaped values in any response of the session checks", False)
                break
        else:
            check("no credential-shaped values in any response of the session checks", True)
    failed = sum(not ok for ok, _, _ in results)
    print(f"\n{len(results) - failed}/{len(results)} ingress checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
