"""Scripted gateway demonstration. Not an autonomous agent: a fixed sequence of HTTP calls.

Signs in as the administrator, issues short-lived credentials for the seeded Inventory Scout and
Shopping Assistant agents, calls the Warden gateway, then revokes the credentials. Credentials are kept
in memory only and never printed. Nothing is deleted and no delegation or task state is created.

Usage (inside the Compose network, so the frontend origin header matches the allowlist):
    docker compose run --rm -e ADMIN_USERNAME -e ADMIN_PASSWORD -v "$PWD/demo/agents:/demo:ro" \\
        backend python /demo/gateway_smoke.py
Environment: ADMIN_USERNAME, ADMIN_PASSWORD, WARDEN_URL (default http://backend:8000),
WARDEN_ORIGIN (default http://127.0.0.1:5173, must be in ADMIN_ALLOWED_ORIGINS).
"""

import http.cookiejar
import json
import os
import sys
import urllib.error
import urllib.request

BASE = os.environ.get("WARDEN_URL", "http://backend:8000")
ORIGIN = os.environ.get("WARDEN_ORIGIN", "http://127.0.0.1:5173")
CREDENTIAL_TTL_SECONDS = 300

jar = http.cookiejar.CookieJar()
admin_opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
plain_opener = urllib.request.build_opener()  # agent calls carry no cookies


def send(opener, method, path, body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(BASE + path, data=data, method=method, headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with opener.open(request, timeout=10) as response:
            return response.status, json.loads(response.read() or b"null")
    except urllib.error.HTTPError as error:
        raw = error.read()
        return error.code, json.loads(raw) if raw else None


def admin(method, path, body=None, csrf=None):
    headers = {"Origin": ORIGIN}
    if csrf:
        headers["X-CSRF-Token"] = csrf
    return send(admin_opener, method, path, body, headers)


def agent(token, method, path, body=None):
    return send(plain_opener, method, "/gateway/merchanthub" + path, body, {"Authorization": f"Bearer {token}"})


def outcome(status, body):
    if isinstance(body, dict) and "error" in body:
        error = body["error"]
        return f"{status} {error.get('code')}" + (f" ({error['reason_code']})" if error.get("reason_code") else "")
    if isinstance(body, list):
        return f"{status} ok, {len(body)} items"
    return f"{status} ok"


def main() -> int:
    status, session = admin("POST", "/api/v1/auth/login", {"username": os.environ["ADMIN_USERNAME"], "password": os.environ["ADMIN_PASSWORD"]})
    if status != 200:
        print(f"administrator sign-in failed: {status}")
        return 1
    csrf = session["csrf_token"]
    _, agents = admin("GET", "/api/v1/agents?limit=100")
    by_name = {a["name"]: a for a in agents}
    issued = {}
    for name in ("Inventory Scout", "Shopping Assistant"):
        if name not in by_name:
            print(f"agent {name!r} not found: run the seed first")
            return 1
        status, cred = admin("POST", f"/api/v1/agents/{by_name[name]['id']}/credentials",
                             {"label": "gateway-smoke", "ttl_seconds": CREDENTIAL_TTL_SECONDS}, csrf)
        if status != 201:
            print(f"credential issuance for {name} failed: {status}")
            return 1
        issued[name] = cred

    scout, assistant = issued["Inventory Scout"]["token"], issued["Shopping Assistant"]["token"]
    checks = [
        ("Inventory Scout", "GET /products", agent(scout, "GET", "/products"), 200),
        ("Inventory Scout", "GET /inventory", agent(scout, "GET", "/inventory"), 200),
        ("Inventory Scout", "GET /orders/1042", agent(scout, "GET", "/orders/1042"), 403),
        ("Inventory Scout", "DELETE /orders/1042", agent(scout, "DELETE", "/orders/1042"), 403),
        ("Inventory Scout", "GET /reports/revenue", agent(scout, "GET", "/reports/revenue"), 403),
        ("Shopping Assistant", "GET /products", agent(assistant, "GET", "/products"), 403),
        ("Shopping Assistant", "GET /orders/1042", agent(assistant, "GET", "/orders/1042"), 403),
        ("Shopping Assistant", "POST /orders/1042/refund", agent(assistant, "POST", "/orders/1042/refund",
                                                               {"amount_cents": 2500, "currency": "USD"}), 403),
    ]
    for name, cred in issued.items():
        admin("POST", f"/api/v1/agents/{by_name[name]['id']}/credentials/{cred['id']}/revoke", {}, csrf)
    checks.append(("Inventory Scout", "GET /products after revocation", agent(scout, "GET", "/products"), 401))
    checks.append(("Shopping Assistant", "GET /products after revocation", agent(assistant, "GET", "/products"), 401))
    admin("POST", "/api/v1/auth/logout", None, csrf)

    failures = 0
    for name, label, (status, body), expected in checks:
        ok = status == expected
        failures += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {name:<18} {label:<34} {outcome(status, body)}")
    print(f"{len(checks) - failures}/{len(checks)} checks passed; credentials revoked")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
