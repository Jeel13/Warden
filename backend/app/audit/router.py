"""Administrator audit explorer. Organization from the session only. Read-only: there is no update or delete.
The log is append-only through the application interface; it is not tamper-proof."""
import uuid
from datetime import datetime
from typing import Literal
from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import and_, func, select
from app.audit.models import AuditEvent
from app.core.errors import ApiError
from app.core.listing import redact, time_range
from app.core.transaction import transaction
from app.delegation.models import ExternalUser
from app.identity.admin_auth import AdminPrincipal
from app.identity.admin_deps import current_admin
from app.identity.models import Administrator, Agent

router = APIRouter(prefix="/api/v1/audit-events", tags=["audit"])
EVENT_TYPE = r"^[a-z_]+(\.[a-z_]+)+$"
CATEGORY = r"^[a-z_]{1,32}$"
TARGET_TYPE = r"^[a-z_]{1,32}$"
OPERATION = r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$"


def _base():
    actor_name = func.coalesce(Administrator.username, Agent.name, ExternalUser.subject)
    return (select(AuditEvent, actor_name)
            .outerjoin(Administrator, and_(AuditEvent.actor_type == "admin", Administrator.id == AuditEvent.actor_id))
            .outerjoin(Agent, and_(AuditEvent.actor_type == "agent", Agent.id == AuditEvent.actor_id))
            .outerjoin(ExternalUser, and_(AuditEvent.actor_type == "customer", ExternalUser.id == AuditEvent.actor_id)))


def _view(e: AuditEvent, actor_name: str | None, details: bool = False) -> dict:
    view = {
        "id": str(e.id), "created_at": e.created_at.isoformat(), "event_type": e.event_type,
        "category": e.event_type.split(".", 1)[0],
        "actor": {"type": e.actor_type, "id": str(e.actor_id) if e.actor_id else None, "name": actor_name},
        "target_type": e.target_type, "target_id": str(e.target_id) if e.target_id else None,
        "request_id": str(e.request_id) if e.request_id else None, "metadata": redact(e.event_metadata or {}),
    }
    if details:
        view["details"] = redact(e.details) if e.details is not None else None
    return view


@router.get("")
async def list_events(
    request: Request, limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0),
    event_type: str | None = Query(None, max_length=64, pattern=EVENT_TYPE),
    category: str | None = Query(None, pattern=CATEGORY),
    actor_type: Literal["admin", "agent", "system", "anonymous", "customer"] | None = None,
    actor_id: uuid.UUID | None = None, target_type: str | None = Query(None, pattern=TARGET_TYPE),
    target_id: uuid.UUID | None = None, request_id: uuid.UUID | None = None,
    operation_id: str | None = Query(None, max_length=100, pattern=OPERATION),
    decision: Literal["ALLOW", "DENY", "REVIEW"] | None = None,
    since: datetime | None = None, until: datetime | None = None,
    principal: AdminPrincipal = Depends(current_admin),
):
    since, until = time_range(since, until)
    stmt = _base().where(AuditEvent.organization_id == principal.organization_id)
    if event_type is not None:
        stmt = stmt.where(AuditEvent.event_type == event_type)
    if category is not None:
        stmt = stmt.where(AuditEvent.event_type.like(category + ".%"))
    for column, value in ((AuditEvent.actor_type, actor_type), (AuditEvent.actor_id, actor_id), (AuditEvent.target_type, target_type),
                          (AuditEvent.target_id, target_id), (AuditEvent.request_id, request_id)):
        if value is not None:
            stmt = stmt.where(column == value)
    if operation_id is not None:
        stmt = stmt.where(AuditEvent.event_metadata["operation_id"].astext == operation_id)
    if decision is not None:
        stmt = stmt.where(AuditEvent.event_metadata["decision"].astext == decision)
    if since is not None:
        stmt = stmt.where(AuditEvent.created_at >= since)
    if until is not None:
        stmt = stmt.where(AuditEvent.created_at < until)
    async with transaction(request) as session:
        rows = (await session.execute(stmt.order_by(AuditEvent.created_at.desc(), AuditEvent.id).limit(limit).offset(offset))).all()
    return [_view(e, name) for e, name in rows]


@router.get("/{event_id}")
async def get_event(request: Request, event_id: uuid.UUID, principal: AdminPrincipal = Depends(current_admin)):
    async with transaction(request) as session:
        row = (await session.execute(_base().where(AuditEvent.id == event_id,
                                                   AuditEvent.organization_id == principal.organization_id))).one_or_none()
    if row is None:
        raise ApiError("not_found")
    return _view(row[0], row[1], details=True)
