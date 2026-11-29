"""Administrator views of delegations and task grants. Organization from the session only. No deletes."""

import uuid

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import select

from app.audit.service import AuditContext, parse_request_id
from app.core.errors import ApiError
from app.core.transaction import transaction
from app.delegation import service
from app.delegation.models import TaskGrant
from app.delegation.schemas import DelegationRead, TaskRead
from app.identity.admin_auth import AdminPrincipal
from app.identity.admin_deps import admin_mutation, current_admin

router = APIRouter(prefix="/api/v1", tags=["delegations"])


def _ctx(request: Request, p: AdminPrincipal) -> AuditContext:
    return AuditContext("admin", p.administrator_id, parse_request_id(getattr(request.state, "request_id", None)))


@router.get("/delegations", response_model=list[DelegationRead])
async def list_delegations(request: Request, limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0),
                           principal: AdminPrincipal = Depends(current_admin)):
    async with transaction(request) as session:
        return [await service.delegation_read(session, d)
                for d in await service.list_delegations(session, principal.organization_id, limit=limit, offset=offset)]


@router.get("/delegations/{delegation_id}", response_model=DelegationRead)
async def get_delegation(request: Request, delegation_id: uuid.UUID, principal: AdminPrincipal = Depends(current_admin)):
    async with transaction(request) as session:
        return await service.delegation_read(session, await service.get_delegation(session, principal.organization_id, delegation_id))


@router.post("/delegations/{delegation_id}/revoke", response_model=DelegationRead)
async def revoke_delegation(request: Request, delegation_id: uuid.UUID, principal: AdminPrincipal = Depends(admin_mutation)):
    async with transaction(request) as session:
        row = await service.revoke_delegation(session, principal.organization_id, delegation_id, by="admin", ctx=_ctx(request, principal))
        return await service.delegation_read(session, row)


async def _task(session, org: uuid.UUID, task_id: uuid.UUID, lock: bool = False) -> TaskGrant:
    stmt = select(TaskGrant).where(TaskGrant.id == task_id, TaskGrant.organization_id == org)
    row = await session.scalar(stmt.with_for_update() if lock else stmt)
    if row is None:
        raise ApiError("not_found")
    return row


@router.get("/task-grants", response_model=list[TaskRead])
async def list_tasks(request: Request, limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0),
                     principal: AdminPrincipal = Depends(current_admin)):
    async with transaction(request) as session:
        rows = (await session.scalars(select(TaskGrant).where(TaskGrant.organization_id == principal.organization_id)
                                      .order_by(TaskGrant.created_at, TaskGrant.id).limit(limit).offset(offset))).all()
        return [service.task_read(t) for t in rows]


@router.get("/task-grants/{task_id}", response_model=TaskRead)
async def get_task(request: Request, task_id: uuid.UUID, principal: AdminPrincipal = Depends(current_admin)):
    async with transaction(request) as session:
        return service.task_read(await _task(session, principal.organization_id, task_id))


@router.post("/task-grants/{task_id}/revoke", response_model=TaskRead)
async def revoke_task(request: Request, task_id: uuid.UUID, principal: AdminPrincipal = Depends(admin_mutation)):
    async with transaction(request) as session:
        task = await _task(session, principal.organization_id, task_id, lock=True)
        return service.task_read(await service.finish_task(session, principal.organization_id, task, status="revoked", ctx=_ctx(request, principal)))
