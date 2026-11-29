from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals.models import Approval
from app.gateway.models import ApiRequest
from app.identity.models import Agent
from app.services.models import Service


def effective_status(a: Approval) -> str:
    return "expired" if a.status == "pending" and a.expires_at <= datetime.now(UTC) else a.status


async def _execution_status(session: AsyncSession, a: Approval) -> str | None:
    if a.execution_request_id is None:
        return None
    return await session.scalar(select(ApiRequest.execution_status).where(ApiRequest.id == a.execution_request_id))


async def admin_view(session: AsyncSession, a: Approval) -> dict[str, Any]:
    agent = await session.scalar(select(Agent).where(Agent.id == a.agent_id))
    service = await session.scalar(select(Service).where(Service.id == a.service_id))
    return {
        "id": str(a.id), "status": effective_status(a), "status_reason": a.status_reason,
        "agent": {"id": str(a.agent_id), "name": agent.name, "agent_type": agent.agent_type},
        "service": {"id": str(a.service_id), "slug": service.slug, "name": service.name},
        "operation_id": a.operation_id, "method": a.http_method, "path_params": a.request["path_params"],
        "body": a.request["body"], "delegation_id": str(a.delegation_id) if a.delegation_id else None,
        "task_grant_id": str(a.task_grant_id) if a.task_grant_id else None,
        "review_requirements": a.review_requirements, "policy_snapshot": a.policy_snapshot,
        "created_at": a.created_at.isoformat(), "expires_at": a.expires_at.isoformat(),
        "decided_by": str(a.decided_by) if a.decided_by else None,
        "decided_at": a.decided_at.isoformat() if a.decided_at else None, "decision_note": a.decision_note,
        "api_request_id": str(a.api_request_id),
        "execution_request_id": str(a.execution_request_id) if a.execution_request_id else None,
        "execution_status": await _execution_status(session, a), "upstream_status": a.upstream_status,
    }


async def agent_view(session: AsyncSession, a: Approval) -> dict[str, Any]:
    """What the requesting agent may see: no administrator identity, note or upstream body."""
    return {
        "id": str(a.id), "status": effective_status(a), "status_reason": a.status_reason, "operation_id": a.operation_id,
        "created_at": a.created_at.isoformat(), "expires_at": a.expires_at.isoformat(),
        "decided_at": a.decided_at.isoformat() if a.decided_at else None,
        "execution_status": await _execution_status(session, a), "upstream_status": a.upstream_status,
    }
