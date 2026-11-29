"""Administrator approval APIs. Organization from the session only. Decisions accept only an optional note."""

import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import and_, or_, select

from app.approvals.models import STATUSES, Approval
from app.approvals.views import admin_view
from app.core.errors import ApiError
from app.core.strictbody import read_model
from app.core.transaction import transaction
from app.identity.admin_auth import AdminPrincipal
from app.identity.admin_deps import admin_mutation, current_admin

router = APIRouter(prefix="/api/v1/approvals", tags=["approvals"])


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")  # no replacement parameters, budgets or anything else
    note: str | None = Field(default=None, min_length=1, max_length=500)


async def _get(session, org: uuid.UUID, approval_id: uuid.UUID) -> Approval:
    a = await session.scalar(select(Approval).where(Approval.id == approval_id, Approval.organization_id == org))
    if a is None:
        raise ApiError("not_found")
    return a


@router.get("")
async def list_approvals(request: Request, status: str | None = Query(None), limit: int = Query(50, ge=1, le=100),
                         offset: int = Query(0, ge=0), principal: AdminPrincipal = Depends(current_admin)):
    if status is not None and status not in STATUSES:
        raise ApiError("validation_error")
    now = datetime.now(UTC)
    stmt = select(Approval).where(Approval.organization_id == principal.organization_id)
    if status == "pending":
        stmt = stmt.where(Approval.status == "pending", Approval.expires_at > now)
    elif status == "expired":
        stmt = stmt.where(or_(Approval.status == "expired", and_(Approval.status == "pending", Approval.expires_at <= now)))
    elif status is not None:
        stmt = stmt.where(Approval.status == status)
    async with transaction(request) as session:
        rows = (await session.scalars(stmt.order_by(Approval.created_at.desc(), Approval.id).limit(limit).offset(offset))).all()
        return [await admin_view(session, a) for a in rows]


@router.get("/{approval_id}")
async def get_approval(request: Request, approval_id: uuid.UUID, principal: AdminPrincipal = Depends(current_admin)):
    async with transaction(request) as session:
        return await admin_view(session, await _get(session, principal.organization_id, approval_id))


async def _result(request: Request, principal: AdminPrincipal, approval_id: uuid.UUID) -> JSONResponse:
    async with transaction(request) as session:
        view = await admin_view(session, await _get(session, principal.organization_id, approval_id))
    return JSONResponse(view, status_code=500 if view["status"] == "executing" else 200)


@router.post("/{approval_id}/approve")
async def approve(request: Request, approval_id: uuid.UUID, principal: AdminPrincipal = Depends(admin_mutation)):
    body = await read_model(request, Decision)
    await request.app.state.gateway.execute_approval(approval_id, principal, body.note, uuid.UUID(request.state.request_id))
    return await _result(request, principal, approval_id)


@router.post("/{approval_id}/reject")
async def reject(request: Request, approval_id: uuid.UUID, principal: AdminPrincipal = Depends(admin_mutation)):
    body = await read_model(request, Decision)
    await request.app.state.gateway.reject_approval(approval_id, principal, body.note, uuid.UUID(request.state.request_id))
    return await _result(request, principal, approval_id)
