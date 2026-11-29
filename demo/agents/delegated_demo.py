"""Scripted delegated-agent demonstration. Not an autonomous agent: a fixed sequence of HTTP calls.

Plays three roles over Warden's public HTTP APIs:
  administrator   signs in, issues a bootstrap credential for the seeded Shopping Assistant, and approves or
                  rejects pending approvals (Specification 07)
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
import time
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
    if isinstance(body, dict) and "status" in body and ("approval_id" in body or "operation_id" in body):
        return f"{status} {body['status']}" + (f" ({body['status_reason']})" if body.get("status_reason") else "")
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
    refund = lambda token, amount, order=1042, key=None: gw("POST", f"/orders/{order}/refund", token,  # noqa: E731
                                                            {"amount_cents": amount, "currency": "USD"}, key or "demo-" + uuid.uuid4().hex)
    decide = lambda approval, verb, body=None: admin.call("POST", f"/api/v1/approvals/{approval['approval_id']}/{verb}", body or {})  # noqa: E731
    outcome = lambda response: response[1].get("status") if isinstance(response[1], dict) else None  # noqa: E731
    def check_status(label, response, expected_http, expected_status, expected_reason=None):
        """An approval decision: the HTTP status and the resulting approval status (and reason) must all match."""
        body = response[1] if isinstance(response[1], dict) else {}
        ok = outcome(response) == expected_status and (expected_reason is None or body.get("status_reason") == expected_reason)
        label = f"{label} -> {expected_status}" + (f" ({expected_reason})" if expected_reason else "")
        results.append((label, response[0] if ok else 0, body, expected_http))  # 0 never matches: reported as FAIL
        return response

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
    def new_task(label, order="1042", budget=6000, ops=1, ttl=None):
        body = {**task_body, "resource_constraints": {"order": [order]}, "limits": {"budget_cents": budget, "max_amount_cents": budget},
                "max_budget_operations": ops, **({"ttl_seconds": ttl} if ttl else {})}
        return check(label, agent.call("POST", "/api/v1/agent/task-grants", body, delegated), 201)[1]
    # Scenario 9 needs an approval that outlives its task; start its 60-second clock first (the minimum task lifetime).
    short = new_task("[9] create a 60-second task", ttl=60)
    short_started = time.monotonic()
    expiring = check("[9] 60-second task: refund 6000 -> 202 pending", refund(short["token"], 6000), 202)[1]
    status, task = check("create task (order 1042, 10000, one refund)", agent.call("POST", "/api/v1/agent/task-grants", task_body, delegated), 201)
    check("[1] task: refund 2500 (below the review threshold) executes", refund(task["token"], 2500), 201)
    check("task: second refund (operation used)", refund(task["token"], 1000), 403)
    check("task: GET /orders/1043 (outside the task)", gw("GET", "/orders/1043", task["token"]), 403)

    status, fresh = check("create a fresh task", agent.call("POST", "/api/v1/agent/task-grants", task_body, delegated), 201)
    big_key = "demo-" + uuid.uuid4().hex
    status, big = check("[2] fresh task: refund 7500 -> 202 pending approval", refund(fresh["token"], 7500, key=big_key), 202)
    check_status("[2] agent reads its approval status", agent.call("GET", big["status_url"], token=fresh["token"]), 200, "pending")
    status, again = check("[3] agent repeats the same request and key", refund(fresh["token"], 7500, key=big_key), 202)
    results.append(("[3] the repeat returns the same approval", 200 if again.get("approval_id") == big["approval_id"] else 0, again, 200))
    check("[14] same key, modified amount", refund(fresh["token"], 7000, key=big_key), 409)
    status, listed = check("administrator lists pending approvals", admin.call("GET", "/api/v1/approvals?status=pending"), 200)
    results.append(("pending list shows the 7500 refund", 200 if any(a["id"] == big["approval_id"] and a["body"]["amount_cents"] == 7500
                                                                     for a in listed) else 0, None, 200))
    check_status("[4] administrator approves the 7500 refund", decide(big, "approve", {"note": "customer confirmed"}), 200, "executed")
    check("[5] duplicate approval", decide(big, "approve"), 409)
    check("[6] agent repeats the request after execution", refund(fresh["token"], 7500, key=big_key), 409)
    check_status("[7] agent sees the executed status", agent.call("GET", big["status_url"], token=fresh["token"]), 200, "executed")
    check("fresh task: refund 12000 (over the task limit)", refund(fresh["token"], 12000), 403)
    status, small = check("create a task with a 3000 budget", agent.call("POST", "/api/v1/agent/task-grants",
                                                                         {**task_body, "limits": {"budget_cents": 3000, "max_amount_cents": 3000},
                                                                          "max_budget_operations": 2}, delegated), 201)
    check("small task: refund 2000", refund(small["token"], 2000), 201)
    check("small task: refund 2000 (over the task budget)", refund(small["token"], 2000), 403)
    check("create a task above the delegation's remaining budget", agent.call("POST", "/api/v1/agent/task-grants",
                                                                              {**task_body, "limits": {"budget_cents": 20000, "max_amount_cents": 10000}}, delegated), 422)

    rejected_task = new_task("[8] create a task for a rejected refund")
    rejected = check("[8] refund 6000 -> 202", refund(rejected_task["token"], 6000), 202)[1]
    check_status("[8] administrator rejects", decide(rejected, "reject", {"note": "not eligible"}), 200, "rejected")
    check("[8] approving a rejected approval", decide(rejected, "approve"), 409)
    revoked_task = new_task("[10] create a task the administrator will revoke")
    revoked = check("[10] refund 6000 -> 202", refund(revoked_task["token"], 6000), 202)[1]
    check("[10] administrator revokes the task", admin.call("POST", f"/api/v1/task-grants/{revoked_task['id']}/revoke"), 200)
    check_status("[10] approving after the task was revoked", decide(revoked, "approve"), 200, "invalidated")
    done_task = new_task("[11] create a task the agent will complete")
    done = check("[11] refund 6000 -> 202", refund(done_task["token"], 6000), 202)[1]
    check("[11] agent completes the task", agent.call("POST", f"/api/v1/agent/task-grants/{done_task['id']}/complete", None, done_task["token"]), 200)
    check_status("[11] approving after the task completed", decide(done, "approve"), 200, "invalidated")
    policy_task = new_task("[13] create a task for a policy change")
    changed = check("[13] refund 6000 -> 202", refund(policy_task["token"], 6000), 202)[1]
    policy = next(p for p in admin.call("GET", "/api/v1/policies?limit=100")[1] if p["name"] == "shopping-assistant-refund")
    status, edited = check("[13] administrator edits the refund policy", admin.call("PATCH", f"/api/v1/policies/{policy['id']}", {
        "expected_version": policy["version"], "description": (policy["description"] or "") + " (edited during the demo)"}), 200)
    check_status("[13] approving after the policy changed", decide(changed, "approve"), 200, "invalidated", "policy_changed")
    check("[13] restore the policy description", admin.call("PATCH", f"/api/v1/policies/{policy['id']}", {
        "expected_version": edited["version"], "description": policy["description"]}), 200)
    budget_task = new_task("[12] create a 6000 task on order 1043", order="1043", ops=2)
    starved = check("[12] refund 5500 -> 202", refund(budget_task["token"], 5500, order=1043), 202)[1]
    check("[12] meanwhile a direct refund of 1000 executes", refund(budget_task["token"], 1000, order=1043), 201)
    check_status("[12] approving with too little task budget left", decide(starved, "approve"), 200, "invalidated", "budget_exceeded")
    check("complete the fresh task", agent.call("POST", f"/api/v1/agent/task-grants/{fresh['id']}/complete", None, fresh["token"]), 200)
    check("completed task: GET /orders/1042", gw("GET", "/orders/1042", fresh["token"]), 401)
    revocation_task = new_task("[15] create a task before the customer revokes")
    orphan = check("[15] refund 6000 -> 202", refund(revocation_task["token"], 6000), 202)[1]
    remaining = 61 - (time.monotonic() - short_started)
    if remaining > 0:
        print(f"waiting {remaining:.0f}s for the 60-second task (and its approval) to expire", file=sys.stderr)
        time.sleep(remaining)
    check_status("[9] approving after the approval expired", decide(expiring, "approve"), 200, "expired")
    status, manage = check("customer management sign-in", customer.call("POST", "/api/v1/customer/login", {
        "organization_slug": env.get("ORGANIZATION_SLUG", "merchanthub-demo"), "username": env["CUSTOMER_USERNAME"], "password": env["CUSTOMER_PASSWORD"]}), 200)
    customer.csrf = manage["csrf_token"]
    check("customer revokes the delegation", customer.call("POST", f"/api/v1/customer/delegations/{exchanged['delegation_id']}/revoke"), 200)
    check("delegated after revocation: GET /orders/1042", gw("GET", "/orders/1042", delegated), 401)
    check("task after delegation revocation: GET /orders/1042", gw("GET", "/orders/1042", small["token"]), 401)
    check_status("[15] approving after the delegation was revoked", decide(orphan, "approve"), 200, "invalidated")
    check("[16] Inventory Scout (independent): GET /products", gw("GET", "/products", scout), 200)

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
