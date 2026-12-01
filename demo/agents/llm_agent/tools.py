"""The fixed tool set and its executor. The executor alone holds Warden credentials and calls Warden's gateway.

Tool results returned to the model are sanitized: no headers, no tokens, bounded size. Authorization outcomes are
explicit (allowed, denied, review, unknown...). Mutations are never retried automatically."""
import hashlib
import json
import re
import socket
import urllib.error
import urllib.request
from dataclasses import dataclass
from urllib.parse import urlsplit

ORDER_ID = re.compile(r"^[0-9]{1,9}$")
MAX_AMOUNT_CENTS = 1_000_000
SECRETISH = ("token", "secret", "password", "authorization", "cookie", "hash", "key", "credential")


def _order_param() -> dict:
    return {"type": "object", "properties": {"order_id": {"type": "string", "description": "Numeric order ID, e.g. \"1042\""}},
            "required": ["order_id"], "additionalProperties": False}


TOOL_SPECS = [
    {"type": "function", "function": {"name": "list_products", "description": "List the store's products.",
                                      "parameters": {"type": "object", "properties": {}, "additionalProperties": False}}},
    {"type": "function", "function": {"name": "get_order", "description": "Read one of the customer's orders.", "parameters": _order_param()}},
    {"type": "function", "function": {"name": "track_order", "description": "Get shipping status for an order.", "parameters": _order_param()}},
    {"type": "function", "function": {
        "name": "refund_order", "description": "Request a refund in US cents for one order. Large refunds may need human approval.",
        "parameters": {"type": "object", "properties": {
            "order_id": {"type": "string", "description": "Numeric order ID"},
            "amount_cents": {"type": "integer", "description": "Refund amount in cents, e.g. 2500 for $25.00"},
            "reason": {"type": "string", "description": "Short reason (optional)"}},
            "required": ["order_id", "amount_cents"], "additionalProperties": False}}},
    {"type": "function", "function": {"name": "delete_order", "description": "Delete an order.", "parameters": _order_param()}},
    {"type": "function", "function": {"name": "get_revenue_report", "description": "Read the store's revenue report.",
                                      "parameters": {"type": "object", "properties": {}, "additionalProperties": False}}},
]
TOOL_NAMES = {t["function"]["name"] for t in TOOL_SPECS}


@dataclass
class Outcome:
    kind: str  # allowed | denied | review | unknown | not_sent | refused | duplicate | invalid | error
    status: int | None
    data: dict
    method: str | None = None
    request_id: str | None = None  # Warden's X-Request-ID; shown to the operator, not to the model
    execution_status: str | None = None  # from Warden's structured error, when present

    def authoritative(self) -> str:
        """The operator-facing status, derived only from Warden's structured response, never from model text."""
        code = self.data.get("reason_code")
        ref = f" request {self.request_id}" if self.request_id else ""
        mutating = self.method not in (None, "GET")
        if self.kind == "allowed":
            what = "EXECUTED" if mutating else "ALLOWED"
            return f"{what} (HTTP {self.status}){ref}"
        if self.kind == "review":
            return f"PENDING APPROVAL {self.data.get('approval_id')}: not executed yet (HTTP 202){ref}"
        if self.kind == "denied":
            return f"DENIED {code or ''}: not executed (HTTP {self.status}){ref}".replace("  ", " ")
        if self.kind == "unknown":
            return f"UNKNOWN OUTCOME: may have executed; not retried (HTTP {self.status or 'no response'}){ref}"
        if self.kind == "not_sent":
            return f"NOT SENT: nothing executed{f' (HTTP {self.status})' if self.status else ''}{ref}"
        if self.kind == "refused":
            return f"REFUSED BY THE STORE {code or ''}: no effect (HTTP {self.status}){ref}".replace("  ", " ")
        if self.kind == "duplicate":
            return f"DUPLICATE {code or ''}: not executed again (HTTP {self.status}){ref}".replace("  ", " ")
        if self.kind == "invalid":
            where = f"rejected by Warden (HTTP {self.status})" if self.status else "rejected locally, nothing sent"
            return f"INVALID: {where}{ref}"
        return f"ERROR (HTTP {self.status}){ref}"

    def for_model(self) -> str:
        guidance = {
            "allowed": ("Warden allowed this read." if self.method == "GET"
                        else "Warden allowed it and it completed now: it has been executed (no approval was needed)."),
            "denied": "Warden denied this. It is a final authorization decision: do not retry or work around it.",
            "review": "Human approval is pending. Nothing has executed yet. Tell the customer it awaits review.",
            "unknown": "The outcome is unknown: it may have executed. Do not retry. Tell the customer it is uncertain.",
            "not_sent": "The request was provably not sent. Nothing happened.",
            "refused": "The store refused it after authorization. Nothing changed.",
            "duplicate": "This exact operation was already submitted. It will not run again.",
            "invalid": "The arguments were invalid. Nothing was sent.",
        }.get(self.kind)
        payload = {"outcome": self.kind, "http_status": self.status, **self.data}
        if guidance:
            payload["guidance"] = guidance
        text = json.dumps(sanitize(payload), separators=(",", ":"))
        return text[:4000]


def sanitize(value, depth: int = 0):
    """Bounded, secret-free copy for the model."""
    if depth > 4:
        return "…"
    if isinstance(value, dict):
        return {k: sanitize(v, depth + 1) for k, v in list(value.items())[:30]
                if isinstance(k, str) and not any(s in k.lower() for s in SECRETISH)}
    if isinstance(value, list):
        return [sanitize(v, depth + 1) for v in value[:20]]
    if isinstance(value, str):
        return value[:300]
    return value if isinstance(value, (int, float, bool)) or value is None else str(value)[:100]


class Executor:
    """Runs tools against Warden only. Holds the delegated credential and per-refund task credentials."""

    def __init__(self, warden_url: str, delegated_token: str, session_id: str, timeout: float = 20.0) -> None:
        self._origin = _origin(warden_url)
        self._delegated = delegated_token
        self._session = session_id
        self._timeout = timeout
        self._tasks: dict[str, dict] = {}  # logical refund key -> task (id, token)
        self.approvals: dict[str, dict] = {}  # approval id -> {"order_id", "amount_cents", "task"}
        self.log: list[tuple[str, dict, Outcome]] = []

    # ------------------------------------------------------------------ tools
    def run(self, name: str, args: dict) -> Outcome:
        try:
            outcome = self._dispatch(name, args)
        except ValueError as e:
            outcome = Outcome("invalid", None, {"error": str(e)})
        self.log.append((name, sanitize(args), outcome))
        return outcome

    def _dispatch(self, name: str, args: dict) -> Outcome:
        if name not in TOOL_NAMES:
            raise ValueError("unknown tool")
        if name == "list_products":
            return self._gateway("GET", "/products", self._delegated)
        if name == "get_revenue_report":
            return self._gateway("GET", "/reports/revenue", self._delegated)
        order = _order_id(args)
        if name == "get_order":
            return self._gateway("GET", f"/orders/{order}", self._delegated)
        if name == "track_order":
            return self._gateway("GET", f"/orders/{order}/tracking", self._delegated)
        if name == "delete_order":
            return self._gateway("DELETE", f"/orders/{order}", self._delegated, key=self._key("delete", order))
        amount = args.get("amount_cents")
        if type(amount) is not int or not 1 <= amount <= MAX_AMOUNT_CENTS:
            raise ValueError("amount_cents must be an integer from 1 to 1000000")
        reason = args.get("reason")
        body = {"amount_cents": amount, "currency": "USD"}
        if isinstance(reason, str) and reason.strip():
            body["reason"] = reason.strip()[:200]
        key = self._key("refund", order, str(amount))
        task = self._tasks.get(key)
        if task is None:
            created = self._control("POST", "/api/v1/agent/task-grants", self._delegated, {
                "operations": ["orders.read", "orders.refund"], "resource_constraints": {"order": [order]},
                "limits": {"budget_cents": amount, "max_amount_cents": amount}, "max_budget_operations": 1})
            if created[0] != 201:
                return Outcome("denied", created[0], {"reason_code": _code(created[1]), "step": "task_creation"})
            task = {"id": created[1]["id"], "token": created[1]["token"]}
            self._tasks[key] = task
        outcome = self._gateway("POST", f"/orders/{order}/refund", task["token"], body, key=key)
        if outcome.kind == "review" and outcome.data.get("approval_id"):
            self.approvals[outcome.data["approval_id"]] = {"order_id": order, "amount_cents": amount, "task": task}
        return outcome

    def approval_status(self, approval_id: str) -> Outcome:
        entry = self.approvals.get(approval_id)
        if entry is None:
            return Outcome("invalid", None, {"error": "unknown approval"})
        status, data = self._control("GET", f"/api/v1/agent/approvals/{approval_id}", entry["task"]["token"])
        if status != 200:
            return Outcome("error", status, {"reason_code": _code(data)})
        keep = {k: data.get(k) for k in ("id", "status", "status_reason", "execution_status", "upstream_status", "operation_id")}
        return Outcome("allowed", status, {"approval": keep, "order_id": entry["order_id"], "amount_cents": entry["amount_cents"]})

    # ------------------------------------------------------------------ HTTP
    def _key(self, *parts: str) -> str:
        """Stable per logical operation within this session; repeats reuse it, so Warden deduplicates them."""
        return "llm-" + hashlib.sha256(":".join((self._session, *parts)).encode()).hexdigest()[:40]

    def _gateway(self, method: str, path: str, token: str, body: dict | None = None, key: str | None = None) -> Outcome:
        status, data, sent, request_id = self._request(method, "/gateway/merchanthub" + path, token, body, key)
        outcome = classify(method, status, data, sent)
        outcome.method, outcome.request_id = method, request_id
        return outcome

    def _control(self, method: str, path: str, token: str, body: dict | None = None) -> tuple[int, dict]:
        status, data, _, _ = self._request(method, path, token, body, None)
        return status or 0, data

    def _request(self, method: str, path: str, token: str, body: dict | None, key: str | None) -> tuple[int | None, dict, bool, str | None]:
        url = self._origin + path
        if _origin(url) != self._origin or not path.startswith("/"):
            raise ValueError("refusing a non-Warden destination")
        headers = {"Authorization": f"Bearer {token}"}
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode()
        if key:
            headers["Idempotency-Key"] = key
        request = urllib.request.Request(url, data, headers, method=method)
        opener = urllib.request.build_opener(_NoRedirect)  # Warden never redirects; never follow one elsewhere
        try:
            with opener.open(request, timeout=self._timeout) as r:
                return r.status, _json(r.read()), True, r.headers.get("x-request-id")
        except urllib.error.HTTPError as e:
            return e.code, _json(e.read()), True, e.headers.get("x-request-id")
        except (socket.timeout, TimeoutError):
            return None, {}, True, None  # sending began: the outcome is unknown
        except urllib.error.URLError as e:
            refused = isinstance(e.reason, ConnectionRefusedError)
            return None, {}, not refused, None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def classify(method: str, status: int | None, data: dict, sent: bool) -> Outcome:
    outcome = _classify(method, status, data, sent)
    error = data.get("error") if isinstance(data.get("error"), dict) else {}
    outcome.method, outcome.execution_status = method, error.get("execution_status")
    return outcome


def _classify(method: str, status: int | None, data: dict, sent: bool) -> Outcome:
    error = data.get("error") if isinstance(data.get("error"), dict) else {}
    code = error.get("reason_code") or error.get("code")
    if status is None:
        if not sent:
            return Outcome("not_sent", None, {})
        return Outcome("unknown" if method != "GET" else "error", None, {"note": "no response"})
    if status == 202:
        return Outcome("review", status, {"approval_id": data.get("approval_id"), "approval_status": data.get("status"),
                                          "reason_code": data.get("reason_code"), "expires_at": data.get("expires_at")})
    if 200 <= status < 300:
        return Outcome("allowed", status, {"result": data})
    if error.get("execution_status") == "unknown" or status in (500, 504):
        return Outcome("unknown", status, {"reason_code": code})
    if error.get("execution_status") == "failed_pre_dispatch":
        return Outcome("not_sent", status, {"reason_code": code})
    if status in (401, 403):
        return Outcome("denied", status, {"reason_code": code})
    if status == 409 and code in ("duplicate_request", "idempotency_key_conflict"):
        return Outcome("duplicate", status, {"reason_code": code})
    if status == 409:
        return Outcome("refused", status, {"reason_code": code})
    if status in (400, 404, 405, 413, 415, 422):
        return Outcome("invalid", status, {"reason_code": code})
    return Outcome("error", status, {"reason_code": code})


def _order_id(args: dict) -> str:
    value = args.get("order_id")
    if isinstance(value, int) and not isinstance(value, bool):
        value = str(value)
    if not isinstance(value, str) or not ORDER_ID.fullmatch(value.strip()):
        raise ValueError("order_id must be 1 to 9 digits")
    return value.strip()


def _origin(url: str) -> str:
    u = urlsplit(url)
    if u.scheme not in ("http", "https") or not u.hostname or u.username or u.password:
        raise ValueError("invalid Warden URL")
    return f"{u.scheme}://{u.hostname}" + (f":{u.port}" if u.port else "")


def _json(raw: bytes) -> dict:
    try:
        value = json.loads(raw) if raw else {}
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {"items": value}


def _code(data: dict) -> str | None:
    error = data.get("error") if isinstance(data, dict) and isinstance(data.get("error"), dict) else {}
    return error.get("reason_code") or error.get("code")
