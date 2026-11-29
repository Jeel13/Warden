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
        self.endpoint_id: uuid.UUID | None = None
        self.operation_id: str | None = None

    def _ctx(self) -> AuditContext:
        return AuditContext("agent", self._principal.agent_id, self.request_id)

    def _latency(self) -> int:
        return max(0, int((time.perf_counter() - self._started) * 1000))

    def set_route(self, service_id: uuid.UUID | None, endpoint_id: uuid.UUID | None, operation_id: str | None) -> None:
        self.service_id, self.endpoint_id, self.operation_id = service_id, endpoint_id, operation_id

    def _route_values(self) -> dict[str, Any]:
        return {"service_id": self.service_id, "endpoint_id": self.endpoint_id, "operation_id": self.operation_id,
                "delegation_id": self.delegation_id, "task_grant_id": self.task_grant_id}

    async def begin(self) -> None:
        p = self._principal
        try:
            async with self._factory() as session, session.begin():
                session.add(ApiRequest(
                    id=self.request_id, organization_id=p.organization_id, agent_id=p.agent_id,
                    credential_id=p.credential_id, http_method=self._method, execution_status="not_dispatched",
                ))
        except Exception as exc:
            raise PersistenceFailure("begin") from exc

    async def reject(self, error_code: str, reason_code: str) -> None:
        """Request rejected before a decision (path, resolution, validation). Never dispatched."""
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

    async def decision_with_reservation(self, decision: Decision, reservation: ReservationRequest) -> None:
        """ALLOW for a budget-consuming operation: lock delegation then task, re-check every authority, check the
        idempotency key, reserve both budgets, persist the decision and dispatch intent, audit, commit.
        Any failure rolls back the whole transaction; nothing is dispatched."""
        p = self._principal
        values: dict[str, Any] = dict(decision=decision.kind.value, reason_code=decision.reason_code, error_code=None,
                                      evidence=evidence_of(decision), execution_status="dispatching", **self._route_values())
        try:
            async with self._factory() as session, session.begin():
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
                    BudgetReservation.idempotency_scope == reservation.idempotency_scope))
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
                await session.execute(update(ApiRequest).where(ApiRequest.id == self.request_id).values(**values))
                await audit.record(
                    session, self._ctx(), organization_id=p.organization_id, event_type="gateway.decision",
                    target_type="api_request", target_id=self.request_id,
                    metadata={"operation_id": self.operation_id, "decision": decision.kind.value,
                              "reason_code": decision.reason_code, "method": self._method},
                    details={"evidence": evidence_of(decision)})
                await audit.record(
                    session, self._ctx(), organization_id=p.organization_id, event_type="budget.reserved",
                    target_type="budget_reservation", target_id=row.id,
                    metadata={"amount_cents": amount, "delegation_id": str(d.id), "task_grant_id": str(t.id) if t else None})
                self.reservation_id = row.id
        except ReservationRefused:
            raise
        except IntegrityError:
            raise ReservationRefused("duplicate_request") from None  # a concurrent duplicate won the unique key
        except Exception as exc:
            raise PersistenceFailure("decision") from exc

    async def _settle(self, session: AsyncSession, settlement: str) -> None:
        """consume | release | retain. Same lock order as the reservation (delegation, then task)."""
        r = await session.scalar(select(BudgetReservation).where(BudgetReservation.id == self.reservation_id))
        if r is None or r.status != "reserved":
            return
        d = await session.scalar(select(Delegation).where(Delegation.id == r.delegation_id).with_for_update())
        t = None
        if r.task_grant_id is not None:
            t = await session.scalar(select(TaskGrant).where(TaskGrant.id == r.task_grant_id).with_for_update())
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
        try:
            async with self._factory() as session, session.begin():
                await session.execute(update(ApiRequest).where(ApiRequest.id == self.request_id).values(
                    execution_status=status, upstream_status=upstream_status, latency_ms=latency,
                    completed_at=func.now(), error_code=error_code))
                await audit.record(
                    session, self._ctx(), organization_id=self._principal.organization_id, event_type=event,
                    target_type="api_request", target_id=self.request_id,
                    metadata={"operation_id": self.operation_id, "upstream_status": upstream_status,
                              "reason": reason, "latency_ms": latency})
                if self.reservation_id is not None and settlement is not None:
                    await self._settle(session, settlement)
        except Exception as exc:
            raise PersistenceFailure("outcome") from exc
