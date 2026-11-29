"""Durable record of one gateway request.

Each method opens a short transaction of its own (never held across an HTTP call) and writes the
`api_requests` update together with its audit event. The row is inserted and committed right after
authentication, so every authenticated request leaves a trace even if it fails immediately."""

import time
import uuid
from typing import Any

from sqlalchemy import func, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.audit.service import AuditContext, audit
from app.gateway.models import ApiRequest
from app.identity.authenticator import AgentPrincipal
from app.policies.domain import Decision, DecisionKind


class PersistenceFailure(Exception):
    """A required durable write failed. Callers must fail closed."""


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
        self.endpoint_id: uuid.UUID | None = None
        self.operation_id: str | None = None

    def _ctx(self) -> AuditContext:
        return AuditContext("agent", self._principal.agent_id, self.request_id)

    def _latency(self) -> int:
        return max(0, int((time.perf_counter() - self._started) * 1000))

    def set_route(self, service_id: uuid.UUID | None, endpoint_id: uuid.UUID | None, operation_id: str | None) -> None:
        self.service_id, self.endpoint_id, self.operation_id = service_id, endpoint_id, operation_id

    def _route_values(self) -> dict[str, Any]:
        return {"service_id": self.service_id, "endpoint_id": self.endpoint_id, "operation_id": self.operation_id}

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

    async def outcome(self, status: str, *, upstream_status: int | None = None, reason: str | None = None,
                      error_code: str | None = None) -> None:
        """status: confirmed_response | failed_pre_dispatch | unknown."""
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
        except Exception as exc:
            raise PersistenceFailure("outcome") from exc
