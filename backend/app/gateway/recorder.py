"""Durable record of one gateway request.

Each method opens a short transaction of its own (never held across an HTTP call) and writes the
`api_requests` update together with its audit event. The row is inserted and committed right after
authentication, so every authenticated request leaves a trace even if it fails immediately."""

import time
import uuid
from typing import Any

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.audit.service import AuditContext, audit
from app.delegation.models import BudgetReservation, Delegation, TaskGrant
from app.gateway.models import ApiRequest
from app.gateway.trace import Trace
from app.identity.authenticator import AgentPrincipal
from app.identity.models import Agent, Credential
from app.policies.domain import Decision, DecisionKind


class PersistenceFailure(Exception):
    """A required durable write failed. Callers must fail closed."""


class ReservationRefused(Exception):
    """The reservation could not be made. Nothing was committed and nothing may be dispatched."""

    def __init__(self, reason: str, original_request_id: uuid.UUID | None = None) -> None:
        super().__init__(reason)
        self.reason = reason  # duplicate_request | idempotency_key_conflict | budget reasons | authority_changed
        self.original_request_id = original_request_id


@dataclass(frozen=True)
class ReservationRequest:
    delegation_id: uuid.UUID
    task_grant_id: uuid.UUID | None
    amount_cents: int
    idempotency_scope: str
    request_hash: str
    legacy_scopes: tuple[str, ...] = ()  # pre-Specification 07 scopes of the same operation (compatibility)


def evidence_of(decision: Decision) -> list[dict[str, Any]]:
    return [
        {"policy_id": m.policy_id, "policy_version": m.policy_version, "rule_id": m.rule_id, "effect": m.effect.value}
        for m in decision.matched
    ]


class RequestRecorder:
    def __init__(
        self, factory: async_sessionmaker[AsyncSession], request_id: uuid.UUID, principal: AgentPrincipal,
        method: str, started: float,
    ) -> None:
        self._factory = factory
        self.request_id = request_id
        self._principal = principal
        self._method = method
        self._started = started
        self.service_id: uuid.UUID | None = None
        self.delegation_id: uuid.UUID | None = None
        self.task_grant_id: uuid.UUID | None = None
        self.reservation_id: uuid.UUID | None = None
        self.approval_id: uuid.UUID | None = None  # set when executing an approved request
        self.endpoint_id: uuid.UUID | None = None
        self.operation_id: str | None = None
        self.trace = Trace()  # recorded at pipeline checkpoints, written with every update of the row

    def _ctx(self) -> AuditContext:
        return AuditContext("agent", self._principal.agent_id, self.request_id)

    def _latency(self) -> int:
        return max(0, int((time.perf_counter() - self._started) * 1000))

    def set_route(self, service_id: uuid.UUID | None, endpoint_id: uuid.UUID | None, operation_id: str | None) -> None:
        self.service_id, self.endpoint_id, self.operation_id = service_id, endpoint_id, operation_id

    def _route_values(self) -> dict[str, Any]:
        return {"service_id": self.service_id, "endpoint_id": self.endpoint_id, "operation_id": self.operation_id,
                "delegation_id": self.delegation_id, "task_grant_id": self.task_grant_id, "trace": self.trace.value()}

    async def begin(self) -> None:
        p = self._principal
        self.trace.mark("authentication", "passed")  # rows exist only for authenticated credentials
        if p.agent_type.value != "delegated":
            for stage in ("delegation", "entitlement", "task"):
                self.trace.mark(stage, "not_applicable")  # independent agents never carry customer authority
        self.trace.at("resolution")
        try:
            async with self._factory() as session, session.begin():
                session.add(ApiRequest(
                    id=self.request_id, organization_id=p.organization_id, agent_id=p.agent_id,
                    credential_id=p.credential_id, http_method=self._method, execution_status="not_dispatched",
                    origin="approval_execution" if self.approval_id is not None else "agent", trace=self.trace.value(),
                ))
        except Exception as exc:
            raise PersistenceFailure("begin") from exc

    async def reject(self, error_code: str, reason_code: str) -> None:
        """Request rejected before a decision (path, resolution, validation). Never dispatched."""
        self.trace.fail(reason_code)
        try:
            async with self._factory() as session, session.begin():
                await session.execute(update(ApiRequest).where(ApiRequest.id == self.request_id).values(
                    error_code=error_code, reason_code=reason_code, execution_status="not_dispatched",
                    latency_ms=self._latency(), completed_at=func.now(), **self._route_values()))
                await audit.record(
                    session, self._ctx(), organization_id=self._principal.organization_id,
                    event_type="gateway.request_rejected", target_type="api_request", target_id=self.request_id,
                    metadata={"error_code": error_code, "reason_code": reason_code, "method": self._method,
                              "operation_id": self.operation_id})
        except Exception as exc:
            raise PersistenceFailure("reject") from exc

    async def decision(self, decision: Decision, *, error_code: str | None) -> None:
        """Persist the decision and, for ALLOW, the dispatch intent, before anything is sent upstream."""
        allow = decision.kind is DecisionKind.ALLOW
        if decision.kind is DecisionKind.DENY:
            self.trace.fail(decision.reason_code)
        elif allow:
            self.trace.mark("dispatch", "unknown")  # the intent is durable: from here on it may be in flight
        values: dict[str, Any] = dict(
            decision=decision.kind.value, reason_code=decision.reason_code, error_code=error_code,
            evidence=evidence_of(decision), execution_status="dispatching" if allow else "not_dispatched",
            **self._route_values(),
        )
        if not allow:
            values.update(latency_ms=self._latency(), completed_at=func.now())
        try:
            async with self._factory() as session, session.begin():
                await session.execute(update(ApiRequest).where(ApiRequest.id == self.request_id).values(**values))
                await audit.record(
                    session, self._ctx(), organization_id=self._principal.organization_id,
                    event_type="gateway.decision", target_type="api_request", target_id=self.request_id,
                    metadata={"operation_id": self.operation_id, "decision": decision.kind.value,
                              "reason_code": decision.reason_code, "method": self._method},
                    details={"evidence": evidence_of(decision)})
        except Exception as exc:
            raise PersistenceFailure("decision") from exc

    async def _reserve(self, session: AsyncSession, reservation: ReservationRequest) -> BudgetReservation:
        """Inside the caller's transaction: lock delegation then task, re-check authority and idempotency, reserve."""
        p = self._principal
        now = datetime.now(UTC)
        d = await session.scalar(select(Delegation).where(
            Delegation.id == reservation.delegation_id, Delegation.organization_id == p.organization_id).with_for_update())
        t = None
        if reservation.task_grant_id is not None:
            t = await session.scalar(select(TaskGrant).where(
                TaskGrant.id == reservation.task_grant_id, TaskGrant.organization_id == p.organization_id).with_for_update())
        credential = await session.scalar(select(Credential).where(Credential.id == p.credential_id))
        agent_status = await session.scalar(select(Agent.status).where(Agent.id == p.agent_id))
        existing = await session.scalar(select(BudgetReservation).where(
            BudgetReservation.idempotency_scope.in_((reservation.idempotency_scope, *reservation.legacy_scopes)))
            .order_by(BudgetReservation.created_at).limit(1))
        if existing is not None:
            if existing.request_hash == reservation.request_hash:
                raise ReservationRefused("duplicate_request", existing.api_request_id)
            raise ReservationRefused("idempotency_key_conflict", existing.api_request_id)
        if (credential is None or credential.revoked_at is not None or credential.expires_at <= now or agent_status != "active"
                or d is None or d.status != "active" or d.expires_at <= now
                or (reservation.task_grant_id is not None and (t is None or t.status != "active" or t.expires_at <= now))):
            raise ReservationRefused("authority_changed")
        amount = reservation.amount_cents
        for holder in [d] + ([t] if t is not None else []):
            if holder.max_amount_cents is None or holder.budget_cents is None or amount > holder.max_amount_cents:
                raise ReservationRefused("amount_limit_exceeded")
            if holder.budget_used_cents + amount > holder.budget_cents:
                raise ReservationRefused("budget_exceeded")
        if t is not None and t.budget_operations_used + 1 > t.max_budget_operations:
            raise ReservationRefused("task_operations_exhausted")
        d.budget_used_cents += amount
        if t is not None:
            t.budget_used_cents += amount
            t.budget_operations_used += 1
        row = BudgetReservation(
            organization_id=p.organization_id, api_request_id=self.request_id, delegation_id=d.id,
            task_grant_id=t.id if t is not None else None, amount_cents=amount,
            idempotency_scope=reservation.idempotency_scope, request_hash=reservation.request_hash, status="reserved")
        session.add(row)
        await session.flush()
        await audit.record(
            session, self._ctx(), organization_id=p.organization_id, event_type="budget.reserved",
            target_type="budget_reservation", target_id=row.id,
            metadata={"amount_cents": amount, "delegation_id": str(d.id), "task_grant_id": str(t.id) if t else None})
        return row

    async def _dispatch_intent(self, session: AsyncSession, decision: Decision, reason_code: str | None = None) -> None:
        self.trace.mark("dispatch", "unknown")
        values: dict[str, Any] = dict(decision=decision.kind.value, reason_code=reason_code or decision.reason_code, error_code=None,
                                      evidence=evidence_of(decision), execution_status="dispatching", **self._route_values())
        await session.execute(update(ApiRequest).where(ApiRequest.id == self.request_id).values(**values))
        await audit.record(
            session, self._ctx(), organization_id=self._principal.organization_id, event_type="gateway.decision",
            target_type="api_request", target_id=self.request_id,
            metadata={"operation_id": self.operation_id, "decision": decision.kind.value,
                      "reason_code": reason_code or decision.reason_code, "method": self._method},
            details={"evidence": evidence_of(decision)})

    async def decision_with_reservation(self, decision: Decision, reservation: ReservationRequest) -> None:
        """ALLOW for a budget-consuming operation: reserve, persist the decision and dispatch intent, audit, commit.
        Any failure rolls back the whole transaction; nothing is dispatched."""
        try:
            async with self._factory() as session, session.begin():
                row = await self._reserve(session, reservation)
                await self._dispatch_intent(session, decision)
                self.reservation_id = row.id
        except ReservationRefused:
            raise
        except IntegrityError:
            raise ReservationRefused("duplicate_request") from None  # a concurrent duplicate won the unique key
        except Exception as exc:
            raise PersistenceFailure("decision") from exc

    # ---------------------------------------------------------------------------------- approvals
    async def create_approval(self, decision: Decision, approval: "Approval", logical_hash: str) -> tuple["Approval", bool]:
        """Persist the REVIEW decision, the approval and its audit event together. Returns (approval, created).

        If a blocking approval already exists for the idempotency scope with the same logical request, that one is
        returned instead (created=False). A different request under the same scope raises ReservationRefused."""
        from app.approvals.models import BLOCKING, Approval
        from app.gateway.delegated import request_hash as logical_request_hash

        values = dict(decision=decision.kind.value, reason_code=decision.reason_code, error_code=None,
                      evidence=evidence_of(decision), execution_status="not_dispatched", latency_ms=self._latency(),
                      completed_at=func.now(), **self._route_values())
        for attempt in (1, 2):
            try:
                async with self._factory() as session, session.begin():
                    existing = None
                    if approval.idempotency_scope is not None:
                        existing = await session.scalar(select(Approval).where(
                            Approval.idempotency_scope == approval.idempotency_scope, Approval.status.in_(BLOCKING)))
                    if existing is not None:
                        stored = existing.request
                        same = logical_request_hash(stored["operation_id"], stored["path_params"], stored["body"]) == logical_hash
                        if not same:
                            raise ReservationRefused("idempotency_key_conflict", existing.api_request_id)
                        values["error_code"] = "approval_pending"
                        await session.execute(update(ApiRequest).where(ApiRequest.id == self.request_id).values(**values))
                        await audit.record(session, self._ctx(), organization_id=self._principal.organization_id,
                                           event_type="gateway.decision", target_type="api_request", target_id=self.request_id,
                                           metadata={"operation_id": self.operation_id, "decision": "REVIEW",
                                                     "reason_code": "duplicate_of_approval", "method": self._method})
                        return existing, False
                    await session.execute(update(ApiRequest).where(ApiRequest.id == self.request_id).values(**values))
                    session.add(approval)
                    await session.flush()
                    await audit.record(session, self._ctx(), organization_id=self._principal.organization_id,
                                       event_type="gateway.decision", target_type="api_request", target_id=self.request_id,
                                       metadata={"operation_id": self.operation_id, "decision": "REVIEW",
                                                 "reason_code": decision.reason_code, "method": self._method},
                                       details={"evidence": evidence_of(decision)})
                    await audit.record(session, self._ctx(), organization_id=self._principal.organization_id,
                                       event_type="approval.created", target_type="approval", target_id=approval.id,
                                       metadata={"operation_id": approval.operation_id, "api_request_id": str(self.request_id)},
                                       details={"review_requirements": approval.review_requirements,
                                                "policy_snapshot": approval.policy_snapshot})
                    return approval, True
            except ReservationRefused:
                raise
            except IntegrityError:
                if attempt == 2:
                    raise PersistenceFailure("approval") from None
                approval = _fresh_copy(approval)  # a concurrent request created it first: return that one
            except Exception as exc:
                raise PersistenceFailure("approval") from exc
        raise PersistenceFailure("approval")  # pragma: no cover

    async def claim_approval(self, decision: Decision, approval_id: uuid.UUID, admin_id: uuid.UUID, note: str | None,
                             reservation: ReservationRequest | None) -> None:
        """Lock the approval, then delegation and task. Pending and unexpired approvals only. Reserve, mark executing,
        persist the dispatch intent and audit, then commit before anything is sent."""
        from app.approvals.models import Approval
        try:
            async with self._factory() as session, session.begin():
                a = await session.scalar(select(Approval).where(
                    Approval.id == approval_id, Approval.organization_id == self._principal.organization_id).with_for_update())
                if a is None or a.status != "pending":
                    raise ReservationRefused("invalid_transition")
                if a.expires_at <= datetime.now(UTC):
                    raise ReservationRefused("approval_expired")
                if reservation is not None:
                    row = await self._reserve(session, reservation)
                    self.reservation_id = row.id
                now = datetime.now(UTC)
                a.status, a.decided_by, a.decided_at, a.decision_note = "executing", admin_id, now, note
                a.execution_request_id = self.request_id
                await session.flush()
                reason = "review_approved" if decision.kind is DecisionKind.REVIEW else decision.reason_code
                await self._dispatch_intent(session, decision, reason)
                admin_ctx = AuditContext("admin", admin_id, self.request_id)
                await audit.record(session, admin_ctx, organization_id=a.organization_id, event_type="approval.approved",
                                   target_type="approval", target_id=a.id, metadata={"has_note": note is not None})
                await audit.record(session, admin_ctx, organization_id=a.organization_id, event_type="approval.execution_claimed",
                                   target_type="approval", target_id=a.id, metadata={"execution_request_id": str(self.request_id)})
        except ReservationRefused:
            raise
        except IntegrityError:
            raise ReservationRefused("duplicate_request") from None
        except Exception as exc:
            raise PersistenceFailure("claim") from exc

    async def _settle_approval(self, session: AsyncSession, status: str, upstream_status: int | None, settlement: str | None) -> None:
        """Same transaction as the outcome: executed, failed or unknown, never back to an executable state."""
        from app.approvals.models import Approval
        if settlement == "consume" or (status == "confirmed_response" and upstream_status is not None and 200 <= upstream_status < 300):
            final = "executed"
        elif settlement == "release":
            final = "failed"
        elif status == "confirmed_response" and self._method not in ("POST", "PUT", "PATCH", "DELETE") and upstream_status is not None:
            final = "failed"  # a non-mutating request with a non-2xx answer changed nothing
        else:
            final = "unknown"
        a = await session.scalar(select(Approval).where(Approval.id == self.approval_id).with_for_update())
        if a is None or a.status != "executing":
            return
        a.status, a.upstream_status = final, upstream_status
        await session.flush()
        await audit.record(session, self._ctx(), organization_id=a.organization_id, event_type=f"approval.{final}",
                           target_type="approval", target_id=a.id,
                           metadata={"upstream_status": upstream_status, "execution_request_id": str(self.request_id)})

    async def _settle(self, session: AsyncSession, settlement: str) -> None:
        """consume | release | retain. Same lock order as the reservation (delegation, then task)."""
        ref = await session.scalar(select(BudgetReservation).where(BudgetReservation.id == self.reservation_id))
        if ref is None:
            return
        d = await session.scalar(select(Delegation).where(Delegation.id == ref.delegation_id).with_for_update())
        t = None
        if ref.task_grant_id is not None:
            t = await session.scalar(select(TaskGrant).where(TaskGrant.id == ref.task_grant_id).with_for_update())
        # Re-read the reservation under its own row lock after the parent locks: settlement happens at most once.
        r = await session.scalar(select(BudgetReservation).where(BudgetReservation.id == self.reservation_id)
                                 .with_for_update().execution_options(populate_existing=True))
        if r.status != "reserved":
            return
        if settlement == "release":
            d.budget_used_cents -= r.amount_cents
            if t is not None:
                t.budget_used_cents -= r.amount_cents
                t.budget_operations_used -= 1
        r.status = {"consume": "consumed", "release": "released", "retain": "unknown"}[settlement]
        r.settled_at = datetime.now(UTC)
        await session.flush()
        await audit.record(
            session, self._ctx(), organization_id=self._principal.organization_id,
            event_type={"consume": "budget.consumed", "release": "budget.released", "retain": "budget.retained"}[settlement],
            target_type="budget_reservation", target_id=r.id, metadata={"amount_cents": r.amount_cents})

    async def outcome(self, status: str, *, upstream_status: int | None = None, reason: str | None = None,
                      error_code: str | None = None, settlement: str | None = None) -> None:
        """status: confirmed_response | failed_pre_dispatch | unknown. `settlement` applies to a reservation."""
        event = {"confirmed_response": "gateway.executed", "failed_pre_dispatch": "gateway.execution_failed",
                 "unknown": "gateway.execution_unknown"}[status]
        latency = self._latency()
        if error_code == "upstream_invalid_response":
            self.trace.mark("dispatch", "unknown")  # a response arrived but could not be trusted
        elif status == "confirmed_response" and upstream_status is not None and 200 <= upstream_status < 300:
            self.trace.mark("dispatch", "passed")
        elif status in ("confirmed_response", "failed_pre_dispatch"):
            self.trace.mark("dispatch", "failed")
        else:
            self.trace.mark("dispatch", "unknown")
        try:
            async with self._factory() as session, session.begin():
                await session.execute(update(ApiRequest).where(ApiRequest.id == self.request_id).values(
                    execution_status=status, upstream_status=upstream_status, latency_ms=latency,
                    completed_at=func.now(), error_code=error_code, trace=self.trace.value()))
                await audit.record(
                    session, self._ctx(), organization_id=self._principal.organization_id, event_type=event,
                    target_type="api_request", target_id=self.request_id,
                    metadata={"operation_id": self.operation_id, "upstream_status": upstream_status,
                              "reason": reason, "latency_ms": latency})
                if self.reservation_id is not None and settlement is not None:
                    await self._settle(session, settlement)
                if self.approval_id is not None:
                    await self._settle_approval(session, status, upstream_status, settlement)
        except Exception as exc:
            raise PersistenceFailure("outcome") from exc


def _fresh_copy(approval):
    """A new, unpersisted copy of an approval (the previous instance was bound to a rolled-back session)."""
    from app.approvals.models import Approval
    cols = {c.name: getattr(approval, c.key) for c in Approval.__table__.columns if c.name not in ("created_at",)}
    cols["id"] = approval.id
    return Approval(**{k: v for k, v in cols.items()})
