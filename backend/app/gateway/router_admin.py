"""Administrator views of gateway requests: the explorer list and the authorization request inspector.
Organization from the session only. Read-only. No request or response bodies exist to expose."""
import uuid
from datetime import datetime
from typing import Literal
from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import aliased
from app.approvals.models import Approval
from app.audit.models import AuditEvent
from app.core.errors import ApiError
from app.core.listing import redact, time_range
from app.core.transaction import transaction
from app.delegation.models import BudgetReservation, Delegation, ExternalUser, TaskGrant
from app.gateway.models import EXECUTION_STATUSES, ApiRequest
from app.gateway.reasons import EXPLANATIONS, external_reason
from app.gateway.trace import explain
from app.identity.admin_auth import AdminPrincipal
from app.identity.admin_deps import current_admin
from app.identity.models import Agent, Credential
from app.policies.models import PolicyRow as Policy
from app.services.models import Service

router = APIRouter(prefix="/api/v1/gateway-requests", tags=["gateway-requests"])
DISPATCH = {"not_dispatched": "no", "failed_pre_dispatch": "not_sent", "confirmed_response": "sent",
            "unknown": "possibly", "dispatching": "possibly"}
OPERATION = r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$"
Original, Execution = aliased(Approval), aliased(Approval)


def _base():
    return (select(ApiRequest, Agent.name, Agent.agent_type, Credential.purpose, Service.slug, Service.name,
                   Original.id, Original.status, Execution.id, Execution.status)
            .join(Agent, and_(Agent.id == ApiRequest.agent_id, Agent.organization_id == ApiRequest.organization_id))
            .join(Credential, Credential.id == ApiRequest.credential_id)
            .outerjoin(Service, and_(Service.id == ApiRequest.service_id, Service.organization_id == ApiRequest.organization_id))
            .outerjoin(Original, Original.api_request_id == ApiRequest.id)
            .outerjoin(Execution, Execution.execution_request_id == ApiRequest.id))


def _summary(row) -> dict:
    r, agent_name, agent_type, purpose, slug, service_name, orig_id, orig_status, exec_id, exec_status = row
    approval = None
    if orig_id is not None:
        approval = {"id": str(orig_id), "status": orig_status, "role": "original"}
    elif exec_id is not None:
        approval = {"id": str(exec_id), "status": exec_status, "role": "execution"}
    return {
        "id": str(r.id), "created_at": r.created_at.isoformat(), "completed_at": r.completed_at.isoformat() if r.completed_at else None,
        "origin": r.origin, "agent": {"id": str(r.agent_id), "name": agent_name, "agent_type": agent_type},
        "credential": {"id": str(r.credential_id), "purpose": purpose},
        "service": {"id": str(r.service_id), "slug": slug, "name": service_name} if r.service_id else None,
        "operation_id": r.operation_id, "method": r.http_method, "decision": r.decision, "reason_code": r.reason_code,
        "error_code": r.error_code, "execution_status": r.execution_status, "upstream_status": r.upstream_status,
        "latency_ms": r.latency_ms, "delegation_id": str(r.delegation_id) if r.delegation_id else None,
        "task_grant_id": str(r.task_grant_id) if r.task_grant_id else None, "approval": approval,
        "dispatch": DISPATCH[r.execution_status], "trace_available": r.trace is not None,
    }


@router.get("")
async def list_requests(
    request: Request, limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0),
    agent_id: uuid.UUID | None = None, service_id: uuid.UUID | None = None,
    operation_id: str | None = Query(None, max_length=100, pattern=OPERATION),
    decision: Literal["ALLOW", "DENY", "REVIEW", "none"] | None = None,
    execution_status: Literal[EXECUTION_STATUSES] | None = None,  # type: ignore[valid-type]
    origin: Literal["agent", "approval_execution"] | None = None,
    since: datetime | None = None, until: datetime | None = None,
    principal: AdminPrincipal = Depends(current_admin),
):
    since, until = time_range(since, until)
    stmt = _base().where(ApiRequest.organization_id == principal.organization_id)
    for column, value in ((ApiRequest.agent_id, agent_id), (ApiRequest.service_id, service_id), (ApiRequest.operation_id, operation_id),
                          (ApiRequest.execution_status, execution_status), (ApiRequest.origin, origin)):
        if value is not None:
            stmt = stmt.where(column == value)
    if decision == "none":
        stmt = stmt.where(ApiRequest.decision.is_(None))
    elif decision is not None:
        stmt = stmt.where(ApiRequest.decision == decision)
    if since is not None:
        stmt = stmt.where(ApiRequest.created_at >= since)
    if until is not None:
        stmt = stmt.where(ApiRequest.created_at < until)
    async with transaction(request) as session:
        rows = (await session.execute(stmt.order_by(ApiRequest.created_at.desc(), ApiRequest.id).limit(limit).offset(offset))).all()
    return [_summary(row) for row in rows]


@router.get("/{request_id}")
async def get_request(request: Request, request_id: uuid.UUID, principal: AdminPrincipal = Depends(current_admin)):
    async with transaction(request) as session:
        view = await request_detail(session, principal.organization_id, request_id)
    if view is None:
        raise ApiError("not_found")
    return view


async def request_detail(session, org: uuid.UUID, request_id: uuid.UUID, scope=None) -> dict | None:
    """The request inspector view. `scope` is an optional extra WHERE clause on ApiRequest (the hosted
    demonstration restricts visitors to their own session's requests). None when not found or out of scope."""
    stmt = _base().where(ApiRequest.id == request_id, ApiRequest.organization_id == org)
    if scope is not None:
        stmt = stmt.where(scope)
    row = (await session.execute(stmt)).one_or_none()
    if row is None:
        return None
    r = row[0]
    view = _summary(row)
    evidence = r.evidence or []
    ids = {uuid.UUID(e["policy_id"]) for e in evidence if e.get("policy_id")}
    names = {}
    if ids:
        names = {p_id: name for p_id, name in await session.execute(
            select(Policy.id, Policy.name).where(Policy.id.in_(ids), Policy.organization_id == org))}
    view["evidence"] = [{**e, "policy_name": names.get(uuid.UUID(e["policy_id"])) if e.get("policy_id") else None} for e in evidence]
    reason = r.reason_code
    view["explanation"] = EXPLANATIONS.get(external_reason(reason)) if reason else None
    view["external_reason_code"] = external_reason(reason) if reason else None
    res = await session.scalar(select(BudgetReservation).where(BudgetReservation.api_request_id == r.id,
                                                               BudgetReservation.organization_id == org))
    view["reservation"] = None if res is None else {
        "id": str(res.id), "amount_cents": res.amount_cents, "status": res.status, "delegation_id": str(res.delegation_id),
        "task_grant_id": str(res.task_grant_id) if res.task_grant_id else None, "created_at": res.created_at.isoformat(),
        "settled_at": res.settled_at.isoformat() if res.settled_at else None}
    view["delegation"] = None
    if r.delegation_id:
        d = await session.scalar(select(Delegation).where(Delegation.id == r.delegation_id, Delegation.organization_id == org))
        if d is not None:
            subject = await session.scalar(select(ExternalUser.subject).where(ExternalUser.id == d.external_user_id))
            view["delegation"] = {"id": str(d.id), "status": d.status, "customer_reference": subject}
    view["task"] = None
    if r.task_grant_id:
        t = await session.scalar(select(TaskGrant).where(TaskGrant.id == r.task_grant_id, TaskGrant.organization_id == org))
        if t is not None:
            view["task"] = {"id": str(t.id), "status": t.status}
    events = (await session.scalars(select(AuditEvent).where(
        AuditEvent.organization_id == org, or_(AuditEvent.request_id == r.id, AuditEvent.target_id == r.id))
        .order_by(AuditEvent.created_at, AuditEvent.event_type).limit(50))).all()
    view["audit_events"] = [{"id": str(e.id), "event_type": e.event_type, "created_at": e.created_at.isoformat(),
                             "actor_type": e.actor_type, "metadata": redact(e.event_metadata)} for e in events]
    view["trace"] = explain(r.trace)
    return view
