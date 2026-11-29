"""Agent credential authentication, reusable by the future gateway.

Authentication establishes identity only. The principal carries no authority over any business
operation and none over a customer: a delegated agent's credential identifies the agent, nothing more.
State is read from the database on every call, so revocation, expiry and suspension apply at once."""

from dataclasses import dataclass
from uuid import UUID

from fastapi import Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ApiError
from app.identity.enums import AgentStatus, AgentType
from app.delegation.models import Delegation, TaskGrant
from app.identity.models import Agent, Credential
from app.identity.tokens import AGENT_TOKEN, hash_token

BEARER = "bearer "


@dataclass(frozen=True)
class AgentPrincipal:
    organization_id: UUID
    agent_id: UUID
    credential_id: UUID
    agent_type: AgentType
    purpose: str  # independent | bootstrap | delegated | task
    delegation_id: UUID | None = None
    task_grant_id: UUID | None = None


# Credential purposes each agent type may hold. Any other combination is rejected outright.
ALLOWED_PURPOSES = {AgentType.INDEPENDENT: {"independent"}, AgentType.DELEGATED: {"bootstrap", "delegated", "task"}}


class AgentAuthenticationError(Exception):
    """`reason` is for internal audit and tests. Callers must expose only one external code."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason  # malformed | unknown | expired | revoked | agent_inactive | purpose_mismatch | parent_inactive


async def _credential_row(session: AsyncSession, condition):
    return (await session.execute(
        select(
            Credential.id, Credential.organization_id, Credential.agent_id, Credential.revoked_at, Credential.purpose,
            Credential.delegation_id, Credential.task_grant_id,
            (Credential.expires_at <= func.now()).label("expired"), Agent.status, Agent.agent_type,
            Delegation.status.label("delegation_status"), Delegation.agent_id.label("delegation_agent_id"),
            (Delegation.expires_at <= func.now()).label("delegation_expired"),
            TaskGrant.status.label("task_status"), TaskGrant.delegation_id.label("task_delegation_id"),
            (TaskGrant.expires_at <= func.now()).label("task_expired"),
        )
        .join(Agent, (Agent.id == Credential.agent_id) & (Agent.organization_id == Credential.organization_id))
        .outerjoin(Delegation, (Delegation.id == Credential.delegation_id)
                   & (Delegation.organization_id == Credential.organization_id))
        .outerjoin(TaskGrant, (TaskGrant.id == Credential.task_grant_id)
                   & (TaskGrant.organization_id == Credential.organization_id))
        .where(condition)
    )).first()


def _principal_from_row(row) -> AgentPrincipal:
    if row is None:
        raise AgentAuthenticationError("unknown")
    if row.revoked_at is not None:
        raise AgentAuthenticationError("revoked")
    if row.expired:
        raise AgentAuthenticationError("expired")
    if row.status != AgentStatus.ACTIVE.value:
        raise AgentAuthenticationError("agent_inactive")
    agent_type = AgentType(row.agent_type)
    if row.purpose not in ALLOWED_PURPOSES[agent_type]:
        raise AgentAuthenticationError("purpose_mismatch")
    # Parent authority is re-checked on every request: a child credential never outlives it.
    if row.purpose in ("delegated", "task"):
        if row.delegation_status != "active" or row.delegation_expired or row.delegation_agent_id != row.agent_id:
            raise AgentAuthenticationError("parent_inactive")
    if row.purpose == "task":
        if row.task_status != "active" or row.task_expired or row.task_delegation_id != row.delegation_id:
            raise AgentAuthenticationError("parent_inactive")
    return AgentPrincipal(
        organization_id=row.organization_id, agent_id=row.agent_id, credential_id=row.id, agent_type=agent_type,
        purpose=row.purpose, delegation_id=row.delegation_id, task_grant_id=row.task_grant_id,
    )


async def principal_for_credential(session: AsyncSession, credential_id: UUID, organization_id: UUID) -> AgentPrincipal:
    """The same checks as bearer authentication, for a stored credential ID (approval execution). No token needed."""
    row = await _credential_row(session, (Credential.id == credential_id) & (Credential.organization_id == organization_id))
    return _principal_from_row(row)


async def authenticate_agent(session: AsyncSession, authorization: str | None) -> AgentPrincipal:
    if authorization is None or not authorization[: len(BEARER)].lower() == BEARER:
        raise AgentAuthenticationError("malformed")
    token = authorization[len(BEARER):]
    if not AGENT_TOKEN.fullmatch(token):  # also rejects admin session tokens (`wds_`)
        raise AgentAuthenticationError("malformed")

    row = await _credential_row(session, Credential.token_hash == hash_token(token))
    return _principal_from_row(row)


async def agent_principal(request: Request) -> AgentPrincipal:
    """FastAPI dependency for future agent-facing routes. One external failure code."""
    headers = request.headers.getlist("authorization")
    async with request.app.state.session_factory() as session:
        try:
            return await authenticate_agent(session, headers[0] if len(headers) == 1 else None)
        except AgentAuthenticationError:
            raise ApiError("invalid_credential", headers={"WWW-Authenticate": "Bearer"}) from None


def principal_with_purpose(*purposes: str):
    """A dependency accepting only credentials of the given purposes. Others get the same 401."""

    async def dependency(request: Request) -> AgentPrincipal:
        principal = await agent_principal(request)
        if principal.purpose not in purposes:
            raise ApiError("invalid_credential", headers={"WWW-Authenticate": "Bearer"})
        return principal

    return dependency
