"""Organization-scoped agent identities and credentials.

Every method filters by `organization_id` (another organization's records behave as missing) and
writes its audit event in the caller's transaction, so a mutation and its audit record commit or
roll back together. Methods flush but never commit."""

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.service import AuditContext, audit
from app.core.errors import ApiError
from app.identity.enums import AgentStatus
from app.identity.models import Agent, Credential
from app.identity.schemas import AgentCreate, CredentialCreate, CredentialRead
from app.identity.tokens import hash_token, new_agent_token

MIN_TTL_SECONDS = 60
MAX_PAGE_SIZE = 100

# allowed (current status) -> (new status)
TRANSITIONS = {
    "suspend": ({AgentStatus.ACTIVE}, AgentStatus.SUSPENDED),
    "reactivate": ({AgentStatus.SUSPENDED}, AgentStatus.ACTIVE),
    "revoke": ({AgentStatus.ACTIVE, AgentStatus.SUSPENDED}, AgentStatus.REVOKED),
}


EVENT_TYPES = {"suspend": "agent.suspended", "reactivate": "agent.reactivated", "revoke": "agent.revoked"}


def credential_status(credential: Credential, now: datetime) -> str:
    if credential.revoked_at is not None:
        return "revoked"
    return "expired" if credential.expires_at <= now else "active"


def to_read(credential: Credential, now: datetime | None = None) -> CredentialRead:
    return CredentialRead(
        id=credential.id, agent_id=credential.agent_id, label=credential.label, created_at=credential.created_at,
        expires_at=credential.expires_at, revoked_at=credential.revoked_at,
        status=credential_status(credential, now or datetime.now(UTC)), purpose=credential.purpose,
    )


def _page(limit: int, offset: int) -> None:
    if not (1 <= limit <= MAX_PAGE_SIZE) or offset < 0:
        raise ApiError("validation_error")


class AgentService:
    def __init__(
        self, session: AsyncSession, organization_id: uuid.UUID, *, default_ttl_seconds: int, max_ttl_seconds: int
    ) -> None:
        self._s = session
        self._org = organization_id
        self._default_ttl, self._max_ttl = default_ttl_seconds, max_ttl_seconds

    # ---- agents ----
    async def create(self, data: AgentCreate, ctx: AuditContext) -> Agent:
        agent = Agent(organization_id=self._org, name=data.name, description=data.description,
                      agent_type=data.agent_type.value, status=AgentStatus.ACTIVE.value)
        try:
            async with self._s.begin_nested():
                self._s.add(agent)
                await self._s.flush()
        except IntegrityError:
            raise ApiError("conflict_name") from None
        await audit.record(self._s, ctx, organization_id=self._org, event_type="agent.registered",
                           target_type="agent", target_id=agent.id, metadata={"agent_type": agent.agent_type})
        return agent

    async def list_agents(self, limit: int = 50, offset: int = 0) -> list[Agent]:
        _page(limit, offset)
        stmt = select(Agent).where(Agent.organization_id == self._org).order_by(Agent.created_at, Agent.id)
        return list((await self._s.scalars(stmt.limit(limit).offset(offset))).all())

    async def get(self, agent_id: uuid.UUID, *, lock: bool = False) -> Agent:
        stmt = select(Agent).where(Agent.id == agent_id, Agent.organization_id == self._org)
        agent = await self._s.scalar(stmt.with_for_update() if lock else stmt)
        if agent is None:
            raise ApiError("not_found")
        return agent

    async def transition(self, agent_id: uuid.UUID, action: str, ctx: AuditContext) -> Agent:
        allowed_from, target = TRANSITIONS[action]
        agent = await self.get(agent_id, lock=True)  # serializes concurrent transitions
        if AgentStatus(agent.status) not in allowed_from:
            raise ApiError("invalid_transition")
        agent.status = target.value
        agent.updated_at = datetime.now(UTC)
        metadata: dict[str, object] = {}
        if target is AgentStatus.REVOKED:
            result = await self._s.execute(
                update(Credential)
                .where(Credential.agent_id == agent.id, Credential.organization_id == self._org,
                       Credential.revoked_at.is_(None))
                .values(revoked_at=func.now())
            )
            metadata["credentials_revoked"] = result.rowcount or 0
        await self._s.flush()
        await audit.record(self._s, ctx, organization_id=self._org, event_type=EVENT_TYPES[action],
                           target_type="agent", target_id=agent.id, metadata=metadata)
        return agent

    # ---- credentials ----
    async def issue_credential(self, agent_id: uuid.UUID, data: CredentialCreate, ctx: AuditContext) -> tuple[Credential, str]:
        agent = await self.get(agent_id, lock=True)
        if agent.status != AgentStatus.ACTIVE.value:
            raise ApiError("agent_not_active")
        ttl = self._default_ttl if data.ttl_seconds is None else data.ttl_seconds
        if not MIN_TTL_SECONDS <= ttl <= self._max_ttl:
            raise ApiError("validation_error")
        token = new_agent_token()
        now = datetime.now(UTC)
        credential = Credential(
            organization_id=self._org, agent_id=agent.id, token_hash=hash_token(token), label=data.label,
            created_at=now, expires_at=now + timedelta(seconds=ttl),
            # The administrator API issues only identity-level credentials. Delegated and task credentials come
            # only from customer consent and task grants.
            purpose="independent" if agent.agent_type == "independent" else "bootstrap",
        )
        self._s.add(credential)
        await self._s.flush()
        await audit.record(self._s, ctx, organization_id=self._org, event_type="credential.issued",
                           target_type="credential", target_id=credential.id,
                           metadata={"agent_id": str(agent.id), "ttl_seconds": ttl, "purpose": credential.purpose})
        return credential, token

    async def list_credentials(self, agent_id: uuid.UUID) -> list[Credential]:
        await self.get(agent_id)
        stmt = (select(Credential).where(Credential.agent_id == agent_id, Credential.organization_id == self._org)
                .order_by(Credential.created_at, Credential.id))
        return list((await self._s.scalars(stmt)).all())

    async def revoke_credential(self, agent_id: uuid.UUID, credential_id: uuid.UUID, ctx: AuditContext) -> Credential:
        await self.get(agent_id)
        credential = await self._s.scalar(
            select(Credential)
            .where(Credential.id == credential_id, Credential.agent_id == agent_id, Credential.organization_id == self._org)
            .with_for_update()
        )
        if credential is None:
            raise ApiError("not_found")
        if credential.revoked_at is not None:
            raise ApiError("invalid_transition")
        credential.revoked_at = datetime.now(UTC)
        await self._s.flush()
        await audit.record(self._s, ctx, organization_id=self._org, event_type="credential.revoked",
                           target_type="credential", target_id=credential.id, metadata={"agent_id": str(agent_id)})
        return credential
