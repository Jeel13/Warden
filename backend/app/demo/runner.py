"""The fixed, server-side scenario runner of the hosted judge demonstration (Specification 10, R3).

The hosted agents are scripted demonstration clients, not LLM agents. Each step performs a fixed sequence of real HTTP
requests through Warden's own ASGI application (the gateway and the agent control APIs, exactly as an external agent
would call them) with the session's in-memory credentials. Every method, path, body and limit is a server-side
constant; the only variables are the session's own fixture IDs. Decisions come from the real pipeline and are stored
as returned. Approve, reject and revoke go through the existing services under the restricted demo-operator.

Idempotency and lifecycle:
- Steps run one at a time per session (an in-process lock; the backend runs one worker) and strictly in order.
- Progress is persisted before and after every call. A step that has a record is never executed again: repeated
  clicks, concurrent requests, refreshes and network retries return the recorded result.
- Gateway mutations carry a stable Idempotency-Key per logical operation (session, step).
- A call without a response within the timeout is recorded as `unknown` and is never retried automatically. The call
  itself is shielded, so Warden still records its real outcome; the visitor can inspect it in the request list.
- Work continues if the visitor's connection drops (the step runs in a shielded task); the next read shows it.
- Before every call the session must still be active and unexpired, and the call uses that session's own tokens, so
  an ended session's step can never act for, or write into, another session.
"""
import asyncio
import copy
import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
import httpx
from sqlalchemy import select
from app.approvals.models import Approval
from app.audit.service import AuditContext
from app.core.errors import ApiError
from app.delegation import service as delegation_service
from app.demo import evidence
from app.demo.models import DemoSession

log = logging.getLogger("warden.demo")
CALL_TIMEOUT_SECONDS = 12.0
LOCK_WAIT_SECONDS = 30.0
BASE = "/gateway/merchanthub"
DELEGATION_OPERATIONS = ["products.read", "orders.read", "orders.tracking", "orders.refund"]
DELEGATION_LIMITS = {"budget_cents": 20000, "max_amount_cents": 20000}
SECRET_KEYS = {"token", "authorization_code", "code_hash", "token_hash", "password", "customer_password"}
MAX_LIST_ITEMS = 8


@dataclass(frozen=True)
class Step:
    id: str
    actor: str            # scout | assistant | customer | reviewer | operator
    decision: str | None = None  # the visitor decision this step demonstrates, if any


STEPS = (
    Step("scout_inventory", "scout"),
    Step("scout_revenue", "scout"),
    Step("request_delegation", "assistant"),
    Step("complete_delegation", "assistant"),
    Step("own_order", "assistant"),
    Step("other_order", "assistant"),
    Step("refund_small", "assistant"),
    Step("refund_review_approve", "assistant", decision="approve"),
    Step("refund_review_reject", "assistant", decision="reject"),
    Step("refund_over_limit", "assistant"),
    Step("revoke_delegation", "operator"),
    Step("use_revoked", "assistant"),
)
BY_ID = {s.id: s for s in STEPS}
ORDER = [s.id for s in STEPS]
# (task budget, per-operation maximum, refund amount) for each refund step
REFUNDS = {"refund_small": (10000, 10000, 2500), "refund_review_approve": (10000, 10000, 7500),
           "refund_review_reject": (6000, 6000, 6000), "refund_over_limit": (3000, 3000, 4000)}


class CallUnknown(Exception):
    """No response arrived in time: the outcome is unknown and must not be retried."""


class SessionGone(Exception):
    """The session ended or expired before the next call."""


def plan(step_id: str, fixtures: dict) -> list[dict]:
    """The exact requests a step makes, for display before it runs. Mirrors the handlers below."""
    own, other = (fixtures.get("orders") or {}).get("own"), (fixtures.get("orders") or {}).get("other")
    task = {"actor": "assistant", "method": "POST", "path": "/api/v1/agent/task-grants"}
    refund = lambda amount: {"actor": "assistant", "method": "POST", "path": f"{BASE}/orders/{own}/refund",  # noqa: E731
                             "body": {"amount_cents": amount, "currency": "USD"}}
    match step_id:
        case "scout_inventory":
            return [{"actor": "scout", "method": "GET", "path": f"{BASE}/inventory"}]
        case "scout_revenue":
            return [{"actor": "scout", "method": "GET", "path": f"{BASE}/reports/revenue"}]
        case "request_delegation":
            return [{"actor": "assistant", "method": "POST", "path": "/api/v1/agent/delegation-requests",
                     "body": {"service_slug": "merchanthub", "operations": DELEGATION_OPERATIONS, "limits": DELEGATION_LIMITS}}]
        case "complete_delegation":
            return [{"actor": "assistant", "method": "GET", "path": "/api/v1/agent/delegation-requests/{consent}"},
                    {"actor": "assistant", "method": "POST", "path": "/api/v1/agent/delegation-requests/{consent}/exchange"}]
        case "own_order":
            return [{"actor": "assistant", "method": "GET", "path": f"{BASE}/orders/{own}"}]
        case "other_order":
            return [{"actor": "assistant", "method": "GET", "path": f"{BASE}/orders/{other}"}]
        case "refund_small" | "refund_review_approve" | "refund_review_reject" | "refund_over_limit":
            budget, maximum, amount = REFUNDS[step_id]
            return [{**task, "body": {"operations": ["orders.read", "orders.refund"], "resource_constraints": {"order": [str(own)]},
                                      "limits": {"budget_cents": budget, "max_amount_cents": maximum}, "max_budget_operations": 1}},
                    refund(amount)]
        case "revoke_delegation":
            return [{"actor": "operator", "method": "REVOKE", "path": "delegation (demo-operator, existing revocation service)"}]
        case "use_revoked":
            return [{"actor": "assistant", "method": "GET", "path": f"{BASE}/orders/{own}", "credential": "delegated"},
                    {"actor": "assistant", "method": "GET", "path": f"{BASE}/orders/{own}", "credential": "task"}]
    raise KeyError(step_id)


def sanitize(value: Any, depth: int = 0) -> Any:
    """Never store or show credentials; keep bodies small. Applied to every recorded response."""
    if depth > 8:
        return "…"
    if isinstance(value, dict):
        return {k: ("[withheld]" if k in SECRET_KEYS else sanitize(v, depth + 1)) for k, v in value.items()}
    if isinstance(value, list):
        items = [sanitize(v, depth + 1) for v in value[:MAX_LIST_ITEMS]]
        if len(value) > MAX_LIST_ITEMS:
            items.append(f"… {len(value) - MAX_LIST_ITEMS} more")
        return items
    return value


def _now() -> str:
    return datetime.now(UTC).isoformat()


class ScenarioRunner:
    def __init__(self, demo) -> None:
        self._demo = demo
        self._factory = demo._factory
        self._client = httpx.AsyncClient(transport=httpx.ASGITransport(app=demo._app), base_url="http://warden.internal")
        self._inflight: set[asyncio.Task] = set()  # shielded work survives a dropped visitor connection

    # ------------------------------------------------------------------ entry points (shielded, serialized)
    async def run_step(self, session_id: uuid.UUID, step_id: str, request_id: uuid.UUID) -> dict:
        if step_id not in BY_ID:
            raise ApiError("not_found")
        return await self._shielded(session_id, lambda: self._run_step(session_id, step_id, request_id))

    async def decide(self, session_id: uuid.UUID, approval_id: uuid.UUID, verb: str, request_id: uuid.UUID) -> dict:
        return await self._shielded(session_id, lambda: self._decide(session_id, approval_id, verb, request_id))

    async def _shielded(self, session_id: uuid.UUID, work) -> dict:
        task = asyncio.ensure_future(self._serialized(session_id, work))
        self._inflight.add(task)
        task.add_done_callback(self._inflight.discard)
        return await asyncio.shield(task)

    async def _serialized(self, session_id: uuid.UUID, work) -> dict:
        lock = self._demo.lock_for(session_id)
        try:
            await asyncio.wait_for(lock.acquire(), timeout=LOCK_WAIT_SECONDS)
        except TimeoutError:
            raise ApiError("demo_step_in_progress") from None
        try:
            return await work()
        finally:
            lock.release()

    # ------------------------------------------------------------------ persistence
    async def _load(self, session_id: uuid.UUID) -> DemoSession:
        async with self._factory() as session:
            row = await session.scalar(select(DemoSession).where(DemoSession.id == session_id))
        if row is None:
            raise ApiError("demo_session_ended")
        return row

    async def _save(self, session_id: uuid.UUID, step_id: str, record: dict, *, request_ids=(), approval_ids=(),
                    delegation_id: uuid.UUID | None = None) -> None:
        """Writes only this session's row. Allowed after the session ended so a finished call is still recorded."""
        async with self._factory() as session, session.begin():
            row = await session.scalar(select(DemoSession).where(DemoSession.id == session_id).with_for_update())
            if row is None:
                return
            row.steps = {**row.steps, step_id: copy.deepcopy(record)}
            if request_ids:
                row.request_ids = [*row.request_ids, *[str(r) for r in request_ids if str(r) not in row.request_ids]]
            if approval_ids:
                row.approval_ids = [*row.approval_ids, *[str(a) for a in approval_ids if str(a) not in row.approval_ids]]
            if delegation_id is not None and row.delegation_id is None:
                row.delegation_id = delegation_id

    def _vault(self, session_id: uuid.UUID) -> dict:
        entry = self._demo.vault.get(session_id)
        if entry is None:
            raise SessionGone
        return entry

    async def _ensure_active(self, session_id: uuid.UUID) -> DemoSession:
        row = await self._load(session_id)
        if row.status != "active" or row.expires_at <= datetime.now(UTC) or session_id not in self._demo.vault:
            raise SessionGone
        return row

    # ------------------------------------------------------------------ calls
    async def _call(self, method: str, path: str, token: str, body: dict | None = None, key: str | None = None) -> dict:
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
        if key:
            headers["Idempotency-Key"] = key
        send = asyncio.ensure_future(self._client.request(method, path, headers=headers, json=body))
        self._inflight.add(send)
        send.add_done_callback(self._inflight.discard)
        try:
            response = await asyncio.wait_for(asyncio.shield(send), timeout=CALL_TIMEOUT_SECONDS)
        except Exception:
            raise CallUnknown from None
        try:
            payload = response.json() if response.content else None
        except ValueError:
            payload = None
        return {"status": response.status_code, "request_id": response.headers.get("x-request-id"), "raw": payload}

    async def _record_call(self, session_id: uuid.UUID, actor: str, method: str, path: str, result: dict,
                           body: dict | None = None) -> tuple[dict, list[str]]:
        """The visitor-facing record of one call: Warden's status and body (sanitized), plus, for gateway requests,
        the decision exactly as the pipeline stored it."""
        call = {"actor": actor, "method": method, "path": path, "status": result["status"], "request_id": result["request_id"],
                "body": sanitize(result["raw"]), "at": _now()}
        if body is not None:
            call["request_body"] = body
        inspectable = []
        if path.startswith(BASE) and result["request_id"]:
            async with self._factory() as session:
                row = await self._load(session_id)
                scope = await evidence.scope_for(session, row, uuid.uuid4())
                stored = await evidence.gateway_record(session, scope, uuid.UUID(result["request_id"]))
            call["gateway"] = stored  # None: rejected before a request record existed (e.g. a revoked credential)
            if stored is not None:
                inspectable.append(result["request_id"])
        return call, inspectable

    # ------------------------------------------------------------------ steps
    async def _run_step(self, session_id: uuid.UUID, step_id: str, request_id: uuid.UUID) -> dict:
        row = await self._load(session_id)
        existing = row.steps.get(step_id)
        if existing is not None:
            if existing["state"] == "running":  # we hold the lock, so nothing runs it: an interrupted step
                existing = {**existing, "state": "unknown", "note": "interrupted"}
                await self._save(session_id, step_id, existing)
            return {"step": step_id, "replayed": True, **existing}
        index = ORDER.index(step_id)
        for previous in ORDER[:index]:
            if (row.steps.get(previous) or {}).get("state") != "done":
                raise ApiError("demo_step_out_of_order")
        try:
            await self._ensure_active(session_id)
        except SessionGone:
            raise ApiError("demo_session_ended") from None
        handler = getattr(self, f"_step_{step_id}")
        record: dict = {"state": "running", "started_at": _now(), "calls": []}
        try:
            result = await handler(session_id, row, record, request_id)
        except CallUnknown:
            record.update(state="unknown", finished_at=_now(),
                          note="No response arrived in time. The outcome is unknown and is not retried automatically.")
            await self._save(session_id, step_id, record)
            log.warning("demo.step_unknown", extra={"event": "demo.step_unknown"})
            return {"step": step_id, "replayed": False, **record}
        except SessionGone:  # the session ended or expired between calls: nothing further was sent
            record.update(state="interrupted", finished_at=_now(), note="The session ended during this step.")
            await self._save(session_id, step_id, record)
            raise ApiError("demo_session_ended") from None
        if result is None:  # waiting for the customer: nothing recorded
            return {"step": step_id, "replayed": False, "state": "waiting_for_customer", "calls": record["calls"]}
        return {"step": step_id, "replayed": False, **result}

    async def _begin(self, session_id: uuid.UUID, step_id: str, record: dict, **extra) -> None:
        """Persist the intent before the first mutation: a step with a record is never executed again."""
        record.update(extra)
        await self._save(session_id, step_id, record)

    async def _finish(self, session_id: uuid.UUID, step_id: str, record: dict, state: str, *, request_ids=(), approval_ids=(),
                      delegation_id=None, **extra) -> dict:
        record.update(state=state, finished_at=_now(), **extra)
        await self._save(session_id, step_id, record, request_ids=request_ids, approval_ids=approval_ids, delegation_id=delegation_id)
        return record

    async def _gateway_step(self, session_id, step_id, record, calls) -> dict:
        """One or more fixed read requests through the gateway."""
        await self._begin(session_id, step_id, record)
        ids = []
        for actor, credential, method, path in calls:
            await self._ensure_active(session_id)
            token = self._token(session_id, credential)
            result = await self._call(method, path, token)
            call, inspectable = await self._record_call(session_id, actor, method, path, result)
            call["credential"] = credential
            record["calls"].append(call)
            ids += inspectable
            await self._save(session_id, step_id, record, request_ids=ids)
        return await self._finish(session_id, step_id, record, "done", request_ids=ids)

    def _token(self, session_id: uuid.UUID, credential: str) -> str:
        vault = self._vault(session_id)
        match credential:
            case "scout" | "assistant":
                return vault["tokens"][credential]
            case "delegated":
                return vault["delegated"]
            case "task":
                return vault["tasks"]["refund_small"]
        raise KeyError(credential)

    async def _step_scout_inventory(self, sid, row, record, rid):
        return await self._gateway_step(sid, "scout_inventory", record, [("scout", "scout", "GET", f"{BASE}/inventory")])

    async def _step_scout_revenue(self, sid, row, record, rid):
        return await self._gateway_step(sid, "scout_revenue", record, [("scout", "scout", "GET", f"{BASE}/reports/revenue")])

    async def _step_request_delegation(self, sid, row, record, rid):
        body = {"service_slug": "merchanthub", "operations": DELEGATION_OPERATIONS, "limits": DELEGATION_LIMITS, "ttl_seconds": 3600}
        await self._begin(sid, "request_delegation", record)
        await self._ensure_active(sid)
        result = await self._call("POST", "/api/v1/agent/delegation-requests", self._token(sid, "assistant"), body)
        call, _ = await self._record_call(sid, "assistant", "POST", "/api/v1/agent/delegation-requests", result, body)
        record["calls"].append(call)
        raw = result["raw"] or {}
        if result["status"] != 201 or "id" not in raw:
            return await self._finish(sid, "request_delegation", record, "failed")
        consent_path = raw.get("consent_url", "")
        consent_path = consent_path[consent_path.find("/consent/"):] if "/consent/" in consent_path else f"/consent/{raw['id']}"
        return await self._finish(sid, "request_delegation", record, "done", output={"consent_id": raw["id"], "consent_path": consent_path})

    async def _step_complete_delegation(self, sid, row, record, rid):
        consent_id = row.steps["request_delegation"]["output"]["consent_id"]
        token = self._token(sid, "assistant")
        path = f"/api/v1/agent/delegation-requests/{consent_id}"
        await self._ensure_active(sid)
        read = await self._call("GET", path, token)  # read-only while the customer has not decided
        raw = read["raw"] or {}
        status = raw.get("status")
        if read["status"] == 200 and status == "pending":
            return None
        call, _ = await self._record_call(sid, "assistant", "GET", path, read)
        record["calls"].append(call)
        if read["status"] != 200 or status != "approved" or not raw.get("authorization_code"):
            return await self._finish(sid, "complete_delegation", record, "failed")
        await self._begin(sid, "complete_delegation", record)
        await self._ensure_active(sid)
        exchanged = await self._call("POST", f"{path}/exchange", token, {"code": raw["authorization_code"]})
        call, _ = await self._record_call(sid, "assistant", "POST", f"{path}/exchange", exchanged)
        record["calls"].append(call)
        body = exchanged["raw"] or {}
        if exchanged["status"] != 201 or not body.get("token"):
            return await self._finish(sid, "complete_delegation", record, "failed")
        delegation_id = uuid.UUID(body["delegation_id"])
        if not await self._owned_by_session_customer(sid, row, delegation_id):
            # Consent came from another customer account (not this session's fictional customer): that authority is
            # not part of this demonstration. Revoke it at once; the token is discarded without ever being used.
            await self._revoke_foreign_delegation(sid, delegation_id, rid)
            return await self._finish(sid, "complete_delegation", record, "failed",
                                      note="The consent was approved by a different customer account than this session's "
                                           "fictional customer. Warden revoked that delegation. End the session to start again.")
        self._vault(sid)["delegated"] = body["token"]  # memory only
        return await self._finish(sid, "complete_delegation", record, "done", delegation_id=delegation_id,
                                  output={"delegation_id": str(delegation_id)})

    async def _owned_by_session_customer(self, sid, row: DemoSession, delegation_id: uuid.UUID) -> bool:
        """The delegation must be the session's own fictional customer's (`<prefix>_c1`), in the demo organization."""
        from app.delegation.models import Delegation, ExternalUser
        async with self._factory() as session:
            subject = await session.scalar(select(ExternalUser.subject).join(
                Delegation, Delegation.external_user_id == ExternalUser.id).where(
                Delegation.id == delegation_id, Delegation.organization_id == row.organization_id,
                ExternalUser.organization_id == row.organization_id))
        return subject == f"{row.fixture_prefix}_c1"

    async def _revoke_foreign_delegation(self, sid, delegation_id: uuid.UUID, rid: uuid.UUID) -> None:
        async with self._factory() as session, session.begin():
            operator = await self._demo._operator(session)
            ctx = AuditContext("admin", operator.administrator_id, rid)
            try:
                await delegation_service.revoke_delegation(session, operator.organization_id, delegation_id, by="admin", ctx=ctx)
            except ApiError as exc:
                if exc.code != "invalid_transition":
                    raise
            await self._demo._operator_audit(session, operator, ctx, sid, "foreign_delegation_revoked", str(delegation_id))

    async def _step_own_order(self, sid, row, record, rid):
        own = row.fixtures["orders"]["own"]
        return await self._gateway_step(sid, "own_order", record, [("assistant", "delegated", "GET", f"{BASE}/orders/{own}")])

    async def _step_other_order(self, sid, row, record, rid):
        other = row.fixtures["orders"]["other"]
        return await self._gateway_step(sid, "other_order", record, [("assistant", "delegated", "GET", f"{BASE}/orders/{other}")])

    async def _refund(self, sid, row, record, step_id: str) -> dict:
        own = row.fixtures["orders"]["own"]
        budget, maximum, amount = REFUNDS[step_id]
        key = f"demo-{sid}-{step_id}"  # stable for this logical operation
        await self._begin(sid, step_id, record, idempotency_key=key)
        await self._ensure_active(sid)
        task_body = {"operations": ["orders.read", "orders.refund"], "resource_constraints": {"order": [str(own)]},
                     "limits": {"budget_cents": budget, "max_amount_cents": maximum}, "max_budget_operations": 1}
        created = await self._call("POST", "/api/v1/agent/task-grants", self._token(sid, "delegated"), task_body)
        call, _ = await self._record_call(sid, "assistant", "POST", "/api/v1/agent/task-grants", created, task_body)
        record["calls"].append(call)
        task = created["raw"] or {}
        if created["status"] != 201 or not task.get("token"):
            return await self._finish(sid, step_id, record, "failed")
        self._vault(sid).setdefault("tasks", {})[step_id] = task["token"]  # memory only
        record["task_id"] = task["id"]
        await self._save(sid, step_id, record)
        await self._ensure_active(sid)
        path, body = f"{BASE}/orders/{own}/refund", {"amount_cents": amount, "currency": "USD"}
        result = await self._call("POST", path, task["token"], body, key)
        call, ids = await self._record_call(sid, "assistant", "POST", path, result, body)
        call["credential"] = "task"
        record["calls"].append(call)
        raw = result["raw"] or {}
        approval_id = raw.get("approval_id") if result["status"] == 202 else None
        if approval_id:
            async with self._factory() as session:
                scope = await evidence.scope_for(session, await self._load(sid), uuid.uuid4())
                owned = await session.scalar(select(Approval.id).where(Approval.id == uuid.UUID(approval_id), scope.approvals()))
            if owned is None:  # defensive: an approval must belong to this session's own delegation
                return await self._finish(sid, step_id, record, "failed", request_ids=ids)
            record["approval_id"] = approval_id
            return await self._finish(sid, step_id, record, "awaiting_decision", request_ids=ids, approval_ids=[approval_id])
        return await self._finish(sid, step_id, record, "done", request_ids=ids)

    async def _step_refund_small(self, sid, row, record, rid):
        return await self._refund(sid, row, record, "refund_small")

    async def _step_refund_review_approve(self, sid, row, record, rid):
        return await self._refund(sid, row, record, "refund_review_approve")

    async def _step_refund_review_reject(self, sid, row, record, rid):
        return await self._refund(sid, row, record, "refund_review_reject")

    async def _step_refund_over_limit(self, sid, row, record, rid):
        return await self._refund(sid, row, record, "refund_over_limit")

    async def _step_revoke_delegation(self, sid, row, record, rid):
        await self._ensure_active(sid)
        await self._begin(sid, "revoke_delegation", record)
        delegation_id = row.delegation_id
        async with self._factory() as session, session.begin():
            operator = await self._demo._operator(session)
            ctx = AuditContext("admin", operator.administrator_id, rid)
            try:
                d = await delegation_service.revoke_delegation(session, operator.organization_id, delegation_id, by="admin", ctx=ctx)
                await self._demo._operator_audit(session, operator, ctx, sid, "delegation_revoked", str(delegation_id))
                outcome = {"status": 200, "body": {"delegation_id": str(d.id), "status": d.status,
                                                   "revoked_at": d.revoked_at.isoformat() if d.revoked_at else None}}
            except ApiError as exc:  # e.g. already revoked by the customer on the customer page
                outcome = {"status": exc.status, "body": {"error": {"code": exc.code}}}
        record["calls"].append({"actor": "operator", "method": "REVOKE", "path": "delegation", "at": _now(), "request_id": None,
                                **outcome})
        return await self._finish(sid, "revoke_delegation", record, "done")

    async def _step_use_revoked(self, sid, row, record, rid):
        own = row.fixtures["orders"]["own"]
        return await self._gateway_step(sid, "use_revoked", record, [
            ("assistant", "delegated", "GET", f"{BASE}/orders/{own}"), ("assistant", "task", "GET", f"{BASE}/orders/{own}")])

    # ------------------------------------------------------------------ visitor decisions
    async def _decide(self, sid: uuid.UUID, approval_id: uuid.UUID, verb: str, request_id: uuid.UUID) -> dict:
        row = await self._load(sid)
        step_id = next((s for s in ("refund_review_approve", "refund_review_reject")
                        if (row.steps.get(s) or {}).get("approval_id") == str(approval_id)), None)
        if step_id is None:
            raise ApiError("not_found")  # only approvals this session's own steps created
        record = copy.deepcopy(row.steps[step_id])
        if record.get("decision") is not None:
            if record["decision"].get("state") == "running":
                record["decision"].update(state="unknown", note="interrupted")
                record["state"] = "unknown"
                await self._save(sid, step_id, record)
            return {"step": step_id, "replayed": True, **record}
        if record["state"] != "awaiting_decision":
            raise ApiError("demo_step_out_of_order")
        if BY_ID[step_id].decision != verb:
            raise ApiError("demo_step_out_of_order")  # this step demonstrates the other decision
        try:
            await self._ensure_active(sid)
        except SessionGone:
            raise ApiError("demo_session_ended") from None
        record["decision"] = {"verb": verb, "state": "running", "at": _now()}
        await self._save(sid, step_id, record)
        gateway = self._demo._app.state.gateway
        note = "approved in the hosted demonstration" if verb == "approve" else "rejected in the hosted demonstration"
        async with self._factory() as session:
            operator = await self._demo._operator(session)
        work = (gateway.execute_approval if verb == "approve" else gateway.reject_approval)(approval_id, operator, note, request_id)
        call = asyncio.ensure_future(work)
        self._inflight.add(call)
        call.add_done_callback(self._inflight.discard)
        error = None
        try:
            await asyncio.wait_for(asyncio.shield(call), timeout=CALL_TIMEOUT_SECONDS)
        except ApiError as exc:
            error = exc.code
        except Exception:
            log.warning("demo.decision_unknown", extra={"event": "demo.decision_unknown"})
            record["decision"].update(state="unknown", finished_at=_now(),
                                      note="No response arrived in time. The outcome is unknown and is not retried automatically.")
            record["state"] = "unknown"
            await self._save(sid, step_id, record)
            return {"step": step_id, "replayed": False, **record}
        async with self._factory() as session, session.begin():
            await self._demo._operator_audit(session, operator, AuditContext("admin", operator.administrator_id, request_id), sid,
                                             f"approval_{'approved' if verb == 'approve' else 'rejected'}", str(approval_id))
        async with self._factory() as session:
            scope = await evidence.scope_for(session, await self._load(sid), operator.administrator_id)
            view = await evidence.approval_view(session, scope, approval_id)
        ids = [view["execution_request_id"]] if view and view.get("execution_request_id") else []
        record["decision"].update(state="done", finished_at=_now(), error_code=error,
                                  approval_status=view["status"] if view else None,
                                  status_reason=view.get("status_reason") if view else None,
                                  execution_request_id=ids[0] if ids else None,
                                  execution_status=view.get("execution_status") if view else None,
                                  upstream_status=view.get("upstream_status") if view else None)
        return {"step": step_id, "replayed": False,
                **await self._finish(sid, step_id, record, "done", request_ids=ids)}

    async def aclose(self) -> None:
        await self._client.aclose()
