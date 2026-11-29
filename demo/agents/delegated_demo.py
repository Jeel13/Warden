"""Scripted delegated-agent demonstration. Not an autonomous agent: a fixed sequence of HTTP calls.

Plays three roles over Warden's public HTTP APIs:
  administrator   signs in and issues a bootstrap credential for the seeded Shopping Assistant
  Shopping Assistant  requests delegation, picks up and exchanges the code, creates tasks, calls the gateway
  customer        signs in through Warden (verified by MerchantHub) and approves the exact consent shown
Credentials, codes and passwords stay in memory and are never printed. It performs real (simulated)
refunds, so run it against an isolated MerchantHub database, not the development dataset.

Environment: WARDEN_URL, WARDEN_ORIGIN, ADMIN_USERNAME, ADMIN_PASSWORD, CUSTOMER_USERNAME (customer_001),
CUSTOMER_PASSWORD, ORGANIZATION_SLUG (merchanthub-demo).
"""

import http.cookiejar
import json
import os
import sys
import urllib.error
import urllib.request
import uuid


class Http:
    def __init__(self, base: str, origin: str, cookies: bool) -> None:
        self.base, self.origin = base, origin
        handlers = [urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())] if cookies else []
        self.opener = urllib.request.build_opener(*handlers)
        self.csrf: str | None = None

    def call(self, method: str, path: str, body=None, token: str | None = None, headers=None):
        h = {"Content-Type": "application/json", **(headers or {})}
        if token:
            h["Authorization"] = f"Bearer {token}"
        else:
            h["Origin"] = self.origin
            if self.csrf:
                h["X-CSRF-Token"] = self.csrf
        data = json.dumps(body).encode() if body is not None else None
        try:
            with self.opener.open(urllib.request.Request(self.base + path, data=data, method=method, headers=h), timeout=15) as r:
                raw = r.read()
                return r.status, json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            raw = e.read()
            return e.code, json.loads(raw) if raw else None


def summary(status, body) -> str:
    if isinstance(body, dict) and "error" in body:
        e = body["error"]
        return f"{status} {e.get('code')}" + (f" ({e['reason_code']})" if e.get("reason_code") else "")
    return f"{status} ok"


def main() -> int:
    env = os.environ
    base, origin = env.get("WARDEN_URL", "http://backend:8000"), env.get("WARDEN_ORIGIN", "http://127.0.0.1:5173")
    admin, agent, customer = Http(base, origin, True), Http(base, origin, False), Http(base, origin, True)
    results: list[tuple[str, int, object, int]] = []

    def check(label, response, expected):
        results.append((label, response[0], response[1], expected))
        return response

    status, session = admin.call("POST", "/api/v1/auth/login", {"username": env["ADMIN_USERNAME"], "password": env["ADMIN_PASSWORD"]})
    if status != 200:
        print(f"administrator sign-in failed: {status}")
        return 1
    admin.csrf = session["csrf_token"]
    agents = {a["name"]: a for a in admin.call("GET", "/api/v1/agents?limit=100")[1]}
    issued = []

    def issue(name):
        status, cred = admin.call("POST", f"/api/v1/agents/{agents[name]['id']}/credentials", {"label": "delegated-demo", "ttl_seconds": 600})
        assert status == 201, status
        issued.append((agents[name]["id"], cred["id"]))
        return cred["token"]

    boot, scout = issue("Shopping Assistant"), issue("Inventory Scout")
    gw = lambda method, path, token, body=None, key=None: agent.call(  # noqa: E731
        method, "/gateway/merchanthub" + path, body, token, {"Idempotency-Key": key} if key else None)
    refund = lambda token, amount, order=1042: gw("POST", f"/orders/{order}/refund", token, {"amount_cents": amount, "currency": "USD"},  # noqa: E731
                                                  "demo-" + uuid.uuid4().hex)

    check("bootstrap credential: GET /products", gw("GET", "/products", boot), 403)

    status, req = check("request delegation", agent.call("POST", "/api/v1/agent/delegation-requests", {
        "service_slug": "merchanthub", "operations": ["products.read", "orders.read", "orders.tracking", "orders.refund"],
        "limits": {"budget_cents": 20000, "max_amount_cents": 20000}, "ttl_seconds": 3600}, boot), 201)
    consent_id = req["id"]
    check("customer sign-in (verified by MerchantHub)", customer.call("POST", "/api/v1/customer/login", {
        "consent_session_id": consent_id, "username": env["CUSTOMER_USERNAME"], "password": env["CUSTOMER_PASSWORD"]}), 200)
    customer.csrf = results[-1][2]["csrf_token"]
    status, view = check("customer views the exact consent", customer.call("GET", f"/api/v1/customer/consents/{consent_id}"), 200)
    check("customer approves", customer.call("POST", f"/api/v1/customer/consents/{consent_id}/approve", {"scope_hash": view["scope_hash"]}), 200)
    status, pickup = check("agent picks up the one-time code", agent.call("GET", f"/api/v1/agent/delegation-requests/{consent_id}", token=boot), 200)
    status, exchanged = check("agent exchanges the code", agent.call("POST", f"/api/v1/agent/delegation-requests/{consent_id}/exchange",
                                                                     {"code": pickup["authorization_code"]}, boot), 201)
    delegated = exchanged["token"]
    check("code replay", agent.call("POST", f"/api/v1/agent/delegation-requests/{consent_id}/exchange", {"code": pickup["authorization_code"]}, boot), 400)

    check("delegated: GET /orders/1042 (own order)", gw("GET", "/orders/1042", delegated), 200)
    check("delegated: GET /orders/2045 (another customer's)", gw("GET", "/orders/2045", delegated), 403)
    check("delegated: GET /inventory", gw("GET", "/inventory", delegated), 403)
    check("delegated: GET /reports/revenue", gw("GET", "/reports/revenue", delegated), 403)
    check("delegated: refund without a task", refund(delegated, 2500), 403)

    task_body = {"operations": ["orders.read", "orders.tracking", "orders.refund"], "resource_constraints": {"order": ["1042"]},
                 "limits": {"budget_cents": 10000, "max_amount_cents": 10000}, "max_budget_operations": 1}
    status, task = check("create task (order 1042, 10000, one refund)", agent.call("POST", "/api/v1/agent/task-grants", task_body, delegated), 201)
    check("task: refund 2500", refund(task["token"], 2500), 201)
    check("task: second refund (operation used)", refund(task["token"], 1000), 403)
    check("task: GET /orders/1043 (outside the task)", gw("GET", "/orders/1043", task["token"]), 403)

    status, fresh = check("create a fresh task", agent.call("POST", "/api/v1/agent/task-grants", task_body, delegated), 201)
    check("fresh task: refund 7500 (review required)", refund(fresh["token"], 7500), 403)
    check("fresh task: refund 12000 (over the task limit)", refund(fresh["token"], 12000), 403)
    status, small = check("create a task with a 3000 budget", agent.call("POST", "/api/v1/agent/task-grants",
                                                                         {**task_body, "limits": {"budget_cents": 3000, "max_amount_cents": 3000},
                                                                          "max_budget_operations": 2}, delegated), 201)
    check("small task: refund 2000", refund(small["token"], 2000), 201)
    check("small task: refund 2000 (over the task budget)", refund(small["token"], 2000), 403)
    check("create a task above the delegation's remaining budget", agent.call("POST", "/api/v1/agent/task-grants",
                                                                              {**task_body, "limits": {"budget_cents": 20000, "max_amount_cents": 10000}}, delegated), 422)

    check("complete the fresh task", agent.call("POST", f"/api/v1/agent/task-grants/{fresh['id']}/complete", None, fresh["token"]), 200)
    check("completed task: GET /orders/1042", gw("GET", "/orders/1042", fresh["token"]), 401)
    status, manage = check("customer management sign-in", customer.call("POST", "/api/v1/customer/login", {
        "organization_slug": env.get("ORGANIZATION_SLUG", "merchanthub-demo"), "username": env["CUSTOMER_USERNAME"], "password": env["CUSTOMER_PASSWORD"]}), 200)
    customer.csrf = manage["csrf_token"]
    check("customer revokes the delegation", customer.call("POST", f"/api/v1/customer/delegations/{exchanged['delegation_id']}/revoke"), 200)
    check("delegated after revocation: GET /orders/1042", gw("GET", "/orders/1042", delegated), 401)
    check("task after delegation revocation: GET /orders/1042", gw("GET", "/orders/1042", small["token"]), 401)
    check("Inventory Scout (independent): GET /products", gw("GET", "/products", scout), 200)

    for agent_id, cred_id in issued:
        admin.call("POST", f"/api/v1/agents/{agent_id}/credentials/{cred_id}/revoke", {})
    admin.call("POST", "/api/v1/auth/logout")

    failures = 0
    for label, status, body, expected in results:
        ok = status == expected
        failures += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {label:<55} {summary(status, body)}")
    print(f"{len(results) - failures}/{len(results)} checks passed; issued credentials revoked")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
