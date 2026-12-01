"""Guided demonstration, scenarios 1 to 13 (Specification 09). A scripted client, not an autonomous agent.

Runs inside the warden-demo project (`demo/stack.sh demo`) and plays three roles over Warden's public APIs:
administrator and customer through the production frontend (WEB_URL, same origin as the dashboard), agents
through the backend origin (WARDEN_URL, where the gateway lives). Every outcome is checked against Warden's
real responses; nothing is hardcoded. Credentials and passwords stay in memory and are never printed.
Environment: WARDEN_URL, WEB_URL, PUBLIC_DASHBOARD, ORGANIZATION_SLUG, ADMIN_USERNAME, ADMIN_PASSWORD, CUSTOMER_USERNAME, CUSTOMER_PASSWORD.
Flags: --approve-in-dashboard (wait for a human to approve scenario 8 in the dashboard instead of the API)."""
import http.cookiejar
import json
import os
import ssl
import sys
import time
import urllib.error
import urllib.request
import uuid

ENV = os.environ
WARDEN = ENV.get("WARDEN_URL", "http://backend:8000")
WEB = ENV.get("WEB_URL", "https://web")
DASHBOARD = ENV.get("PUBLIC_DASHBOARD", "https://127.0.0.1:28443")
ORIGIN = DASHBOARD  # browser origin the administrator and customer APIs expect
NEEDED_BALANCE = 10000  # 2500 + 7500 executed on order 1042 by this run


def tls_context():
    # The local evaluation certificate is self-signed and issued for 127.0.0.1, not the internal host name "web".
    ctx = ssl.create_default_context()
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
    return ctx


class Http:
    def __init__(self, base: str, browser: bool) -> None:
        self.base, self.browser, self.csrf = base, browser, None
        handlers = [urllib.request.HTTPSHandler(context=tls_context())]
        if browser:
            handlers.append(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.opener = urllib.request.build_opener(*handlers)

    def call(self, method, path, body=None, token=None, headers=None):
        h = {"Content-Type": "application/json", **(headers or {})}
        if token:
            h["Authorization"] = f"Bearer {token}"
        if self.browser:
            h["Origin"] = ORIGIN
            if self.csrf:
                h["X-CSRF-Token"] = self.csrf
        data = json.dumps(body).encode() if body is not None else None
        try:
            with self.opener.open(urllib.request.Request(self.base + path, data=data, method=method, headers=h), timeout=30) as r:
                raw = r.read()
                return r.status, json.loads(raw) if raw else None, r.headers.get("x-request-id")
        except urllib.error.HTTPError as e:
            raw = e.read()
            try:
                return e.code, json.loads(raw) if raw else None, e.headers.get("x-request-id")
            except ValueError:
                return e.code, None, e.headers.get("x-request-id")


results: list[tuple[str, bool, str]] = []


def check(n, label, ok, detail=""):
    results.append((f"[{n:>2}] {label}", bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'}  [{n:>2}] {label}{f'  ({detail})' if detail else ''}", flush=True)
    return ok


def reason(body):
    e = (body or {}).get("error") or {}
    return e.get("reason_code") or e.get("code") or ""


def main() -> int:
    approve_in_dashboard = "--approve-in-dashboard" in sys.argv
    admin, customer, agent = Http(WEB, True), Http(WEB, True), Http(WARDEN, False)
    status, session, _ = admin.call("POST", "/api/v1/auth/login", {"username": ENV["ADMIN_USERNAME"], "password": ENV["ADMIN_PASSWORD"]})
    if status != 200:
        print(f"administrator sign-in failed ({status})")
        return 1
    admin.csrf = session["csrf_token"]
    agents = {a["name"]: a for a in admin.call("GET", "/api/v1/agents?limit=100")[1]}
    issued = []

    def issue(name):
        s, cred, _ = admin.call("POST", f"/api/v1/agents/{agents[name]['id']}/credentials", {"label": "guided-demo", "ttl_seconds": 3600})
        assert s == 201, s
        issued.append((agents[name]["id"], cred["id"]))
        return cred["token"]

    def gw(method, path, token, body=None, key=None):
        return agent.call(method, "/gateway/merchanthub" + path, body, token, {"Idempotency-Key": key} if key else None)

    def refund(token, amount, key=None):
        return gw("POST", "/orders/1042/refund", token, {"amount_cents": amount, "currency": "USD"}, key or f"guided-{uuid.uuid4().hex}")

    def task(token, budget, max_amount):
        s, t, _ = agent.call("POST", "/api/v1/agent/task-grants", {
            "operations": ["orders.read", "orders.refund"], "resource_constraints": {"order": ["1042"]},
            "limits": {"budget_cents": budget, "max_amount_cents": max_amount}, "max_budget_operations": 1}, token)
        assert s == 201, (s, t)
        return t

    evidence = {}
    try:
        scout, boot = issue("Inventory Scout"), issue("Shopping Assistant")
        s, body, rid = gw("GET", "/inventory", scout)
        check(1, "Inventory Scout reads inventory", s == 200, f"{s}, {len(body or [])} items, request {rid}")
        s, body, rid = gw("GET", "/reports/revenue", scout)
        check(2, "Inventory Scout is denied the revenue report", s == 403, f"{s} {reason(body)}")
        evidence["denied"] = rid

        s, req, _ = agent.call("POST", "/api/v1/agent/delegation-requests", {
            "service_slug": "merchanthub", "operations": ["products.read", "orders.read", "orders.tracking", "orders.refund"],
            "limits": {"budget_cents": 20000, "max_amount_cents": 20000}, "ttl_seconds": 3600}, boot)
        s1, login, _ = customer.call("POST", "/api/v1/customer/login", {"consent_session_id": req["id"], "username": ENV["CUSTOMER_USERNAME"],
                                                                      "password": ENV["CUSTOMER_PASSWORD"]})
        customer.csrf = (login or {}).get("csrf_token")
        _, view, _ = customer.call("GET", f"/api/v1/customer/consents/{req['id']}")
        s2, _, _ = customer.call("POST", f"/api/v1/customer/consents/{req['id']}/approve", {"scope_hash": view["scope_hash"]})
        _, pickup, _ = agent.call("GET", f"/api/v1/agent/delegation-requests/{req['id']}", token=boot)
        s3, ex, _ = agent.call("POST", f"/api/v1/agent/delegation-requests/{req['id']}/exchange", {"code": pickup["authorization_code"]}, boot)
        check(3, "Customer signs in, reviews and consents; agent exchanges the one-time code", (s, s1, s2, s3) == (201, 200, 200, 201),
              f"consent page {DASHBOARD}/consent/{req['id']}")
        delegated, delegation_id = ex["token"], ex["delegation_id"]

        s, order, rid = gw("GET", "/orders/1042", delegated)
        check(4, "Shopping Assistant reads the customer's own order 1042", s == 200 and order["customer_id"] == ENV["CUSTOMER_USERNAME"], f"{s}")
        refundable = order["total_cents"] - order["refunded_cents"]
        if refundable < NEEDED_BALANCE:
            print(f"\nOrder 1042 has only {refundable} cents refundable left (needs {NEEDED_BALANCE}). This demo environment was used "
                  "already. Reset it with: demo/stack.sh reset")
            return 1
        s, body, _ = gw("GET", "/orders/2045", delegated)
        check(5, "Shopping Assistant is denied another customer's order 2045", s == 403, f"{s} {reason(body)}")

        a = task(delegated, 10000, 10000)
        s, body, rid = refund(a["token"], 2500)
        check(6, "Task-scoped refund of 2500 cents executes", s == 201, f"{s}, request {rid}")
        evidence["direct"] = rid

        b = task(delegated, 10000, 10000)  # a fresh task with sufficient budget
        s, pending, rid = refund(b["token"], 7500)
        check(7, "Refund of 7500 cents under a fresh task requires review", s == 202 and pending["status"] == "pending",
              f"{s}, approval {pending.get('approval_id')}")
        approval_id = pending["approval_id"]
        if approve_in_dashboard:
            print(f"      approve it in the dashboard: {DASHBOARD}/approvals/{approval_id}", flush=True)
            for _ in range(300):
                _, a8, _ = admin.call("GET", f"/api/v1/approvals/{approval_id}")
                if a8["status"] != "pending":
                    break
                time.sleep(1)
        else:
            _, a8, _ = admin.call("POST", f"/api/v1/approvals/{approval_id}/approve", {"note": "guided demo"})
        check(8, "Administrator approves the exact stored request", a8["status"] in ("executed", "executing", "failed", "unknown"),
              f"status {a8['status']}")
        _, status_view, _ = agent.call("GET", pending["status_url"], token=b["token"])
        _, ex_req, _ = admin.call("GET", f"/api/v1/gateway-requests/{a8.get('execution_request_id')}")
        check(9, "Warden revalidated and executed it once (separate execution record, reservation consumed)",
              status_view["status"] == "executed" and ex_req["origin"] == "approval_execution" and ex_req["dispatch"] == "sent"
              and (ex_req.get("reservation") or {}).get("status") == "consumed", f"upstream {status_view.get('upstream_status')}")
        evidence["execution"] = a8.get("execution_request_id")

        c = task(delegated, 3000, 3000)  # the delegation still has 10000 left: only the task's limit applies
        s, body, rid = refund(c["token"], 4000)
        check(10, "Refund above the task's per-operation limit is denied", s == 403 and reason(body) == "amount_limit_exceeded",
              f"{s} {reason(body)}")
        evidence["limit"] = rid

        s, manage, _ = customer.call("POST", "/api/v1/customer/login", {"organization_slug": ENV.get("ORGANIZATION_SLUG", "merchanthub-demo"),
                                                                        "username": ENV["CUSTOMER_USERNAME"], "password": ENV["CUSTOMER_PASSWORD"]})
        customer.csrf = (manage or {}).get("csrf_token")
        s, _, _ = customer.call("POST", f"/api/v1/customer/delegations/{delegation_id}/revoke")
        check(11, "The customer revokes the delegation", s == 200, f"{s}")
        s1, _, _ = gw("GET", "/orders/1042", delegated)
        s2, _, _ = gw("GET", "/orders/1042", a["token"])
        check(12, "The revoked delegated and task credentials are refused", (s1, s2) == (401, 401), f"{s1}, {s2}")

        _, summary, _ = admin.call("GET", "/api/v1/dashboard/summary")
        _, denied, _ = admin.call("GET", f"/api/v1/gateway-requests/{evidence['limit']}")
        stages = {x["stage"]: x["status"] for x in denied["trace"]["stages"]}
        _, deleg, _ = admin.call("GET", f"/api/v1/delegations/{delegation_id}")
        check(13, "Dashboard evidence: counts, inspector trace and revoked delegation",
              summary["approval_executions"]["total"] >= 1 and stages.get("budget") == "failed" and deleg["status"] == "revoked",
              f"{summary['requests']['total']} original requests, {summary['approval_executions']['total']} approval execution(s)")
        print("\nOpen in the dashboard (sign in first):")
        print(f"  overview            {DASHBOARD}/")
        print(f"  approved execution  {DASHBOARD}/requests/{evidence['execution']}")
        print(f"  approval            {DASHBOARD}/approvals/{approval_id}")
        print(f"  limit denial        {DASHBOARD}/requests/{evidence['limit']}")
        print(f"  revenue denial      {DASHBOARD}/requests/{evidence['denied']}")
        print(f"  delegation          {DASHBOARD}/delegations/{delegation_id}")
    finally:
        for agent_id, cred_id in issued:
            admin.call("POST", f"/api/v1/agents/{agent_id}/credentials/{cred_id}/revoke", {})
        admin.call("POST", "/api/v1/auth/logout")
    failed = sum(not ok for _, ok, _ in results)
    print(f"\n{len(results) - failed}/{len(results)} scenarios passed; credentials issued for this run were revoked")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
