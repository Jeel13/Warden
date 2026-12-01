"""Agent-facing control APIs. Authenticated with agent credentials of specific purposes only."""

import uuid

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from app.audit.service import AuditContext, parse_request_id
from app.core.errors import ApiError
from app.core.strictbody import read_model
from app.core.transaction import transaction
from app.delegation import service
from app.delegation.models import Delegation
from app.delegation.schemas import CodeExchange, DelegationRequestCreate, TaskCreate
from app.demo import consent_guard
from app.identity.authenticator import AgentPrincipal, principal_with_purpose
from sqlalchemy import select

router = APIRouter(prefix="/api/v1/agent", tags=["agent"])
any_agent = principal_with_purpose("independent", "bootstrap", "delegated", "task")
bootstrap = principal_with_purpose("bootstrap")
delegated = principal_with_purpose("delegated")
delegated_or_task = principal_with_purpose("delegated", "task")
NO_STORE = {"Cache-Control": "no-store"}


def _ctx(request: Request, p: AgentPrincipal) -> AuditContext:
    return AuditContext("agent", p.agent_id, parse_request_id(getattr(request.state, "request_id", None)))


def _request_view(request: Request, row, code: str | None = None, delegation_id=None) -> dict:
    view = {
        "id": str(row.id), "status": "expired" if row.status in ("pending", "approved") and row.expires_at <= service.now() else row.status,
        "scope": row.scope, "delegation_ttl_seconds": row.requested_ttl_seconds, "expires_at": row.expires_at.isoformat(),
        "consent_url": request.app.state.settings.consent_url_base + str(row.id),
    }
    if delegation_id is not None:
        view["delegation_id"] = str(delegation_id)
    if code is not None:
        view["authorization_code"] = code  # minted for this authenticated read only; single use, 60 seconds
    return view


@router.post("/delegation-requests", status_code=201)
async def create_delegation_request(request: Request, principal: AgentPrincipal = Depends(bootstrap)):
    body = await read_model(request, DelegationRequestCreate)
    s = request.app.state.settings
    raw = {"operations": body.operations, "resource_constraints": body.resource_constraints, "limits": body.limits}
    async with transaction(request) as session:
        row = await service.create_request(
            session, principal, service_slug=body.service_slug, raw_scope=raw, ttl_seconds=body.ttl_seconds,
            identity_service_slug=s.identity_service_slug, max_ttl_seconds=s.delegation_max_ttl_seconds,
            consent_ttl_seconds=s.consent_ttl_seconds, ctx=_ctx(request, principal))
        return JSONResponse(_request_view(request, row), status_code=201)


@router.get("/delegation-requests/{request_id}")
async def read_delegation_request(request: Request, request_id: uuid.UUID, principal: AgentPrincipal = Depends(bootstrap)):
    async with transaction(request) as session:
        row, code = await service.read_request_for_agent(session, principal, request_id, _ctx(request, principal))
        if code is not None and not await consent_guard.approver_allowed(request, session, request_id):
            raise ApiError("invalid_grant")  # hosted demonstration, wrong customer: rolled back, no code is issued
        delegation_id = await session.scalar(select(Delegation.id).where(
            Delegation.organization_id == row.organization_id, Delegation.consent_session_id == row.id))
        return JSONResponse(_request_view(request, row, code, delegation_id), headers=NO_STORE)


@router.post("/delegation-requests/{request_id}/exchange", status_code=201)
async def exchange(request: Request, request_id: uuid.UUID, principal: AgentPrincipal = Depends(bootstrap)):
    body = await read_model(request, CodeExchange)
    async with transaction(request) as session:
        credential, token, delegation = await service.exchange_code(session, principal, request_id, body.code, _ctx(request, principal))
        if not await consent_guard.approver_allowed(request, session, request_id):
            raise ApiError("invalid_grant")  # rolled back: the credential is never committed or returned
        payload = {"credential_id": str(credential.id), "token": token, "purpose": "delegated",
                   "delegation_id": str(delegation.id), "expires_at": credential.expires_at.isoformat()}
    return JSONResponse(payload, status_code=201, headers=NO_STORE)


@router.post("/task-grants", status_code=201)
async def create_task_grant(request: Request, principal: AgentPrincipal = Depends(delegated)):
    body = await read_model(request, TaskCreate)
    s = request.app.state.settings
    raw = {"operations": body.operations, "resource_constraints": body.resource_constraints, "limits": body.limits}
    async with transaction(request) as session:
        task, token = await service.create_task(
            session, principal, raw_scope=raw, max_budget_operations=body.max_budget_operations, ttl_seconds=body.ttl_seconds,
            default_ttl=s.task_default_ttl_seconds, max_ttl=s.task_max_ttl_seconds, ctx=_ctx(request, principal))
        payload = {**service.task_read(task), "token": token}
    return JSONResponse(_jsonable(payload), status_code=201, headers=NO_STORE)


@router.get("/task-grants/{task_id}")
async def read_task_grant(request: Request, task_id: uuid.UUID, principal: AgentPrincipal = Depends(delegated_or_task)):
    async with transaction(request) as session:
        return _jsonable(service.task_read(await service.get_task_for_agent(session, principal, task_id)))


@router.post("/task-grants/{task_id}/complete")
async def complete_task_grant(request: Request, task_id: uuid.UUID, principal: AgentPrincipal = Depends(delegated_or_task)):
    async with transaction(request) as session:
        task = await service.get_task_for_agent(session, principal, task_id, lock=True)
        return _jsonable(service.task_read(await service.finish_task(
            session, principal.organization_id, task, status="completed", ctx=_ctx(request, principal))))


def _jsonable(d: dict) -> dict:
    return {k: (v.isoformat() if hasattr(v, "isoformat") else str(v) if isinstance(v, uuid.UUID) else v) for k, v in d.items()}


@router.get("/approvals/{approval_id}")
async def read_approval(request: Request, approval_id: uuid.UUID, principal: AgentPrincipal = Depends(any_agent)):
    """The original agent only; for delegated approvals only a credential of the same delegation (never bootstrap)."""
    from app.approvals.models import Approval
    from app.approvals.views import agent_view
    async with transaction(request) as session:
        a = await session.scalar(select(Approval).where(
            Approval.id == approval_id, Approval.organization_id == principal.organization_id, Approval.agent_id == principal.agent_id))
        if a is None or (a.delegation_id is not None and principal.delegation_id != a.delegation_id):
            raise ApiError("not_found")
        return await agent_view(session, a)
