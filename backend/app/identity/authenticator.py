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
from app.identity.models import Agent, Credential
from app.identity.tokens import AGENT_TOKEN, hash_token

BEARER = "bearer "


@dataclass(frozen=True)
class AgentPrincipal:
    organization_id: UUID
    agent_id: UUID
    credential_id: UUID
    agent_type: AgentType


class AgentAuthenticationError(Exception):
    """`reason` is for internal audit and tests. Callers must expose only one external code."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason  # malformed | unknown | expired | revoked | agent_inactive


async def authenticate_agent(session: AsyncSession, authorization: str | None) -> AgentPrincipal:
    if authorization is None or not authorization[: len(BEARER)].lower() == BEARER:
        raise AgentAuthenticationError("malformed")
    token = authorization[len(BEARER):]
    if not AGENT_TOKEN.fullmatch(token):  # also rejects admin session tokens (`wds_`)
        raise AgentAuthenticationError("malformed")

    row = (await session.execute(
        select(
            Credential.id, Credential.organization_id, Credential.agent_id, Credential.revoked_at,
            (Credential.expires_at <= func.now()).label("expired"), Agent.status, Agent.agent_type,
        )
        .join(Agent, (Agent.id == Credential.agent_id) & (Agent.organization_id == Credential.organization_id))
        .where(Credential.token_hash == hash_token(token))
    )).first()
    if row is None:
        raise AgentAuthenticationError("unknown")
    if row.revoked_at is not None:
        raise AgentAuthenticationError("revoked")
    if row.expired:
        raise AgentAuthenticationError("expired")
    if row.status != AgentStatus.ACTIVE.value:
        raise AgentAuthenticationError("agent_inactive")
    return AgentPrincipal(
        organization_id=row.organization_id, agent_id=row.agent_id, credential_id=row.id,
        agent_type=AgentType(row.agent_type),
    )


async def agent_principal(request: Request) -> AgentPrincipal:
    """FastAPI dependency for future agent-facing routes. One external failure code."""
    headers = request.headers.getlist("authorization")
    async with request.app.state.session_factory() as session:
        try:
            return await authenticate_agent(session, headers[0] if len(headers) == 1 else None)
        except AgentAuthenticationError:
            raise ApiError("invalid_credential", headers={"WWW-Authenticate": "Bearer"}) from None
