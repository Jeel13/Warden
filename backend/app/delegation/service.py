"""Delegation requests, customer consent, code exchange, task grants and revocation.

Every query is organization-scoped. Mutations write their audit events in the caller's transaction.
Plaintext tokens and codes are returned once and only their SHA-256 hashes are stored."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.service import AuditContext, audit
from app.core.errors import ApiError
from app.delegation.models import ConsentSession, Delegation, EndpointControl, ExternalUser, TaskGrant
from app.delegation.scope import Scope, ScopeError, canonical, check_narrows, parse_scope, scope_hash
from app.identity.authenticator import AgentPrincipal
from app.identity.models import Agent, Credential
from app.identity.tokens import CODE_TOKEN, constant_time_equals, hash_token, new_agent_token, new_authorization_code
from app.policies.models import PolicyRow
from app.services.models import Endpoint, Service

CODE_TTL = timedelta(seconds=60)


def now() -> datetime:
    return datetime.now(UTC)


def effective_status(status: str, expires_at: datetime) -> str:
    return "expired" if status == "active" and expires_at <= now() else status


# ---------------------------------------------------------------------------------------------- scope checks
async def _validated_scope(
    session: AsyncSession, org: uuid.UUID, agent_id: uuid.UUID, service_id: uuid.UUID, raw: dict[str, Any]
) -> tuple[Scope, set[str]]:
    """Parse a requested scope and check it against registered endpoints and the agent's policy ceiling.

    Returns the scope and the set of budget-consuming operations it contains."""
    try:
        scope = parse_scope({k: v for k, v in raw.items() if v is not None})
    except ScopeError as exc:
        raise ApiError("invalid_scope", detail=exc.detail) from None
    endpoints = (await session.scalars(select(Endpoint).where(
        Endpoint.organization_id == org, Endpoint.service_id == service_id, Endpoint.enabled.is_(True),
        Endpoint.operation_id.in_(scope.operations)))).all()
    if {e.operation_id for e in endpoints} != set(scope.operations):
        raise ApiError("invalid_scope", detail="operations: contains an unknown operation")
    resource_types = {e.resource_context["resource_type"] for e in endpoints if e.resource_context}
    if not set(scope.resource_constraints) <= resource_types:
        raise ApiError("invalid_scope", detail="resource_constraints: constrains a resource type no operation uses")

    # Ceiling: each operation must be granted to this agent by at least one enabled policy with an allow rule.
    policies = (await session.scalars(select(PolicyRow).where(
        PolicyRow.organization_id == org, PolicyRow.service_id == service_id, PolicyRow.enabled.is_(True),
        PolicyRow.target["agent_ids"].contains([str(agent_id)])))).all()
    for op in scope.operations:
        if not any(op in p.target.get("operation_ids", []) and any(r.get("effect") == "allow" for r in p.rules) for p in policies):
            raise ApiError("scope_exceeded", detail="operations: exceeds the agent's configured authority")

    controls = (await session.scalars(select(EndpointControl).where(
        EndpointControl.organization_id == org, EndpointControl.endpoint_id.in_([e.id for e in endpoints])))).all()
    by_endpoint = {e.id: e.operation_id for e in endpoints}
    budget_ops = {by_endpoint[c.endpoint_id] for c in controls if c.budget_field}
    if budget_ops and (scope.limits.budget_cents is None or scope.limits.max_amount_cents is None):
        raise ApiError("invalid_scope", detail="limits: budget_cents and max_amount_cents are required for budget-consuming operations")
    return scope, budget_ops


# ---------------------------------------------------------------------------------------------- delegation requests
async def create_request(
    session: AsyncSession, principal: AgentPrincipal, *, service_slug: str, raw_scope: dict[str, Any], ttl_seconds: int,
    identity_service_slug: str, max_ttl_seconds: int, consent_ttl_seconds: int, ctx: AuditContext,
) -> ConsentSession:
    org = principal.organization_id
    if service_slug != identity_service_slug:
        raise ApiError("invalid_scope", detail="service_slug: no trusted identity provider for this service")
    service = await session.scalar(select(Service).where(Service.organization_id == org, Service.slug == service_slug,
                                                         Service.enabled.is_(True)))
    if service is None:
        raise ApiError("invalid_scope", detail="service_slug: unknown service")
    if not 60 <= ttl_seconds <= max_ttl_seconds:
        raise ApiError("invalid_scope", detail="ttl_seconds: out of range")
    scope, _ = await _validated_scope(session, org, principal.agent_id, service.id, raw_scope)
    created = now()
    row = ConsentSession(
        organization_id=org, agent_id=principal.agent_id, credential_id=principal.credential_id, service_id=service.id,
        scope=canonical(scope), scope_hash=scope_hash(scope, agent_id=str(principal.agent_id), service_id=str(service.id),
                                                       ttl_seconds=ttl_seconds),
        requested_ttl_seconds=ttl_seconds, status="pending", created_at=created,
        expires_at=created + timedelta(seconds=consent_ttl_seconds),
    )
    session.add(row)
    await session.flush()
    await audit.record(session, ctx, organization_id=org, event_type="delegation.requested", target_type="consent_session",
                       target_id=row.id, metadata={"service_id": str(service.id), "ttl_seconds": ttl_seconds},
                       details={"scope": row.scope})
    return row


async def _own_request(session: AsyncSession, principal: AgentPrincipal, request_id: uuid.UUID, *, lock: bool) -> ConsentSession:
    stmt = select(ConsentSession).where(
        ConsentSession.id == request_id, ConsentSession.organization_id == principal.organization_id,
        ConsentSession.agent_id == principal.agent_id, ConsentSession.credential_id == principal.credential_id)
    row = await session.scalar(stmt.with_for_update() if lock else stmt)
    if row is None:
        raise ApiError("not_found")
    return row


async def read_request_for_agent(session: AsyncSession, principal: AgentPrincipal, request_id: uuid.UUID, ctx: AuditContext) -> tuple[ConsentSession, str | None]:
    """Only the initiating credential may read. Each read of an approved request mints a fresh one-time code."""
    row = await _own_request(session, principal, request_id, lock=True)
    code = None
    if row.status == "approved" and row.expires_at > now():
        code = new_authorization_code()
        row.code_hash, row.code_expires_at = hash_token(code), now() + CODE_TTL  # replaces any earlier code
        await session.flush()
        await audit.record(session, ctx, organization_id=row.organization_id, event_type="delegation.code_issued",
                           target_type="consent_session", target_id=row.id)
    return row, code


async def exchange_code(
    session: AsyncSession, principal: AgentPrincipal, request_id: uuid.UUID, code: str, ctx: AuditContext
) -> tuple[Credential, str, Delegation]:
    try:
        row = await _own_request(session, principal, request_id, lock=True)  # serializes concurrent exchanges
    except ApiError:
        raise ApiError("invalid_grant") from None
    valid = (
        row.status == "approved" and row.expires_at > now() and row.code_hash is not None
        and row.code_expires_at is not None and row.code_expires_at > now()
        and CODE_TOKEN.fullmatch(code) is not None and constant_time_equals(row.code_hash, hash_token(code))
    )
    if not valid:
        raise ApiError("invalid_grant")
    delegation = await session.scalar(select(Delegation).where(
        Delegation.organization_id == row.organization_id, Delegation.consent_session_id == row.id).with_for_update())
    if delegation is None or delegation.status != "active" or delegation.expires_at <= now():
        raise ApiError("invalid_grant")
    row.status, row.code_hash, row.code_expires_at = "exchanged", None, None
    token = new_agent_token()
    credential = Credential(
        organization_id=row.organization_id, agent_id=principal.agent_id, token_hash=hash_token(token),
        label="delegated", created_at=now(), expires_at=delegation.expires_at,  # never outlives the delegation
        purpose="delegated", delegation_id=delegation.id)
    session.add(credential)
    await session.flush()
    await audit.record(session, ctx, organization_id=row.organization_id, event_type="credential.issued",
                       target_type="credential", target_id=credential.id,
                       metadata={"agent_id": str(principal.agent_id), "purpose": "delegated", "delegation_id": str(delegation.id)})
    return credential, token, delegation


# ---------------------------------------------------------------------------------------------- consent
async def consent_for_customer(session: AsyncSession, customer, consent_id: uuid.UUID, *, lock: bool = False) -> ConsentSession:
    if customer.consent_session_id != consent_id:  # a customer session is bound to exactly one consent session
        raise ApiError("not_found")
    stmt = select(ConsentSession).where(ConsentSession.id == consent_id, ConsentSession.organization_id == customer.organization_id)
    row = await session.scalar(stmt.with_for_update() if lock else stmt)
    if row is None:
        raise ApiError("not_found")
    return row


async def consent_view(session: AsyncSession, customer, consent_id: uuid.UUID) -> dict[str, Any]:
    row = await consent_for_customer(session, customer, consent_id)
    agent = await session.scalar(select(Agent).where(Agent.id == row.agent_id, Agent.organization_id == row.organization_id))
    service = await session.scalar(select(Service).where(Service.id == row.service_id, Service.organization_id == row.organization_id))
    return {
        "id": str(row.id), "status": "expired" if row.status == "pending" and row.expires_at <= now() else row.status,
        "agent": {"name": agent.name, "agent_type": agent.agent_type}, "service": {"name": service.name, "slug": service.slug},
        "operations": row.scope["operations"], "resource_constraints": row.scope["resource_constraints"],
        "limits": row.scope["limits"], "delegation_ttl_seconds": row.requested_ttl_seconds,
        "expires_at": row.expires_at.isoformat(), "scope_hash": row.scope_hash,
    }


async def decide(
    session: AsyncSession, customer, consent_id: uuid.UUID, *, approve: bool, shown_scope_hash: str,
    entitled: frozenset[str] | None, customer_active: bool, ctx: AuditContext,
) -> tuple[ConsentSession, Delegation | None]:
    row = await consent_for_customer(session, customer, consent_id, lock=True)
    if row.status != "pending" or row.expires_at <= now():
        raise ApiError("invalid_transition")
    if not constant_time_equals(row.scope_hash, shown_scope_hash):
        raise ApiError("invalid_transition")  # the decision must be about exactly the scope that was displayed
    row.external_user_id, row.decided_at = customer.external_user_id, now()
    if not approve:
        row.status = "rejected"
        await session.flush()
        await audit.record(session, ctx, organization_id=row.organization_id, event_type="consent.rejected",
                           target_type="consent_session", target_id=row.id)
        return row, None
    if not customer_active or entitled is None or not set(row.scope["operations"]) <= entitled:
        raise ApiError("entitlement_insufficient")
    limits = row.scope.get("limits", {})
    delegation = Delegation(
        organization_id=row.organization_id, agent_id=row.agent_id, service_id=row.service_id,
        external_user_id=customer.external_user_id, consent_session_id=row.id, operations=row.scope["operations"],
        resource_constraints=row.scope["resource_constraints"], budget_cents=limits.get("budget_cents"),
        max_amount_cents=limits.get("max_amount_cents"), status="active", created_at=now(),
        expires_at=now() + timedelta(seconds=row.requested_ttl_seconds))
    session.add(delegation)
    row.status = "approved"
    await session.flush()
    await audit.record(session, ctx, organization_id=row.organization_id, event_type="consent.approved",
                       target_type="consent_session", target_id=row.id)
    await audit.record(session, ctx, organization_id=row.organization_id, event_type="delegation.created",
                       target_type="delegation", target_id=delegation.id,
                       metadata={"agent_id": str(row.agent_id), "service_id": str(row.service_id)}, details={"scope": row.scope})
    return row, delegation


# ---------------------------------------------------------------------------------------------- delegations
async def delegation_read(session: AsyncSession, d: Delegation) -> dict[str, Any]:
    subject = await session.scalar(select(ExternalUser.subject).where(ExternalUser.id == d.external_user_id))
    return {
        "id": d.id, "agent_id": d.agent_id, "service_id": d.service_id, "subject": subject, "operations": d.operations,
        "resource_constraints": d.resource_constraints, "budget_cents": d.budget_cents, "budget_used_cents": d.budget_used_cents,
        "max_amount_cents": d.max_amount_cents, "status": effective_status(d.status, d.expires_at), "expires_at": d.expires_at,
        "created_at": d.created_at, "revoked_at": d.revoked_at, "revoked_by": d.revoked_by,
    }


async def list_delegations(session: AsyncSession, org: uuid.UUID, *, external_user_id: uuid.UUID | None = None,
                           limit: int = 50, offset: int = 0) -> list[Delegation]:
    stmt = select(Delegation).where(Delegation.organization_id == org)
    if external_user_id is not None:
        stmt = stmt.where(Delegation.external_user_id == external_user_id)
    return list((await session.scalars(stmt.order_by(Delegation.created_at, Delegation.id).limit(limit).offset(offset))).all())


async def get_delegation(session: AsyncSession, org: uuid.UUID, delegation_id: uuid.UUID, *,
                         external_user_id: uuid.UUID | None = None, lock: bool = False) -> Delegation:
    stmt = select(Delegation).where(Delegation.id == delegation_id, Delegation.organization_id == org)
    if external_user_id is not None:
        stmt = stmt.where(Delegation.external_user_id == external_user_id)
    row = await session.scalar(stmt.with_for_update() if lock else stmt)
    if row is None:
        raise ApiError("not_found")
    return row


async def revoke_delegation(session: AsyncSession, org: uuid.UUID, delegation_id: uuid.UUID, *, by: str, ctx: AuditContext,
                            external_user_id: uuid.UUID | None = None) -> Delegation:
    """Revokes the delegation, its tasks and every child credential. Already dispatched operations are not recalled."""
    row = await get_delegation(session, org, delegation_id, external_user_id=external_user_id, lock=True)
    if row.status != "active":
        raise ApiError("invalid_transition")
    row.status, row.revoked_at, row.revoked_by = "revoked", now(), by
    tasks = await session.execute(update(TaskGrant).where(
        TaskGrant.organization_id == org, TaskGrant.delegation_id == row.id, TaskGrant.status == "active")
        .values(status="revoked", revoked_at=func.now()))
    creds = await session.execute(update(Credential).where(
        Credential.organization_id == org, Credential.delegation_id == row.id, Credential.revoked_at.is_(None))
        .values(revoked_at=func.now()))
    await session.flush()
    await audit.record(session, ctx, organization_id=org, event_type="delegation.revoked", target_type="delegation",
                       target_id=row.id, metadata={"revoked_by": by, "tasks_revoked": tasks.rowcount or 0,
                                                   "credentials_revoked": creds.rowcount or 0})
    return row


# ---------------------------------------------------------------------------------------------- task grants
def task_read(t: TaskGrant) -> dict[str, Any]:
    return {
        "id": t.id, "delegation_id": t.delegation_id, "agent_id": t.agent_id, "operations": t.operations,
        "resource_constraints": t.resource_constraints, "budget_cents": t.budget_cents, "budget_used_cents": t.budget_used_cents,
        "max_amount_cents": t.max_amount_cents, "max_budget_operations": t.max_budget_operations,
        "budget_operations_used": t.budget_operations_used, "status": effective_status(t.status, t.expires_at),
        "expires_at": t.expires_at, "created_at": t.created_at, "completed_at": t.completed_at, "revoked_at": t.revoked_at,
    }


def _delegation_scope(d: Delegation) -> Scope:
    limits = {k: v for k, v in (("budget_cents", d.budget_cents), ("max_amount_cents", d.max_amount_cents)) if v is not None}
    return parse_scope({"operations": d.operations, "resource_constraints": d.resource_constraints, "limits": limits})


async def create_task(
    session: AsyncSession, principal: AgentPrincipal, *, raw_scope: dict[str, Any], max_budget_operations: int,
    ttl_seconds: int | None, default_ttl: int, max_ttl: int, ctx: AuditContext,
) -> tuple[TaskGrant, str]:
    org = principal.organization_id
    delegation = await session.scalar(select(Delegation).where(
        Delegation.id == principal.delegation_id, Delegation.organization_id == org,
        Delegation.agent_id == principal.agent_id).with_for_update())  # same lock order as reservations
    if delegation is None or delegation.status != "active" or delegation.expires_at <= now():
        raise ApiError("invalid_credential")
    ttl = default_ttl if ttl_seconds is None else ttl_seconds
    if not 60 <= ttl <= max_ttl:
        raise ApiError("invalid_scope", detail="ttl_seconds: out of range")
    scope, budget_ops = await _validated_scope(session, org, principal.agent_id, delegation.service_id, raw_scope)
    remaining = None if delegation.budget_cents is None else delegation.budget_cents - delegation.budget_used_cents
    try:
        check_narrows(_delegation_scope(delegation), scope, parent_remaining_budget=remaining)
    except ScopeError as exc:
        raise ApiError("scope_exceeded", detail=exc.detail) from None
    if budget_ops and max_budget_operations < 1:
        raise ApiError("invalid_scope", detail="max_budget_operations: must allow at least one budget-consuming operation")
    created = now()
    task = TaskGrant(
        organization_id=org, agent_id=principal.agent_id, delegation_id=delegation.id, service_id=delegation.service_id,
        operations=list(scope.operations), resource_constraints={k: list(v) for k, v in scope.resource_constraints.items()},
        budget_cents=scope.limits.budget_cents, max_amount_cents=scope.limits.max_amount_cents,
        max_budget_operations=max_budget_operations, status="active", created_at=created,
        expires_at=min(created + timedelta(seconds=ttl), delegation.expires_at))  # never outlives the delegation
    session.add(task)
    await session.flush()
    token = new_agent_token()
    credential = Credential(
        organization_id=org, agent_id=principal.agent_id, token_hash=hash_token(token), label="task", created_at=created,
        expires_at=task.expires_at, purpose="task", delegation_id=delegation.id, task_grant_id=task.id)
    session.add(credential)
    await session.flush()
    await audit.record(session, ctx, organization_id=org, event_type="task.created", target_type="task_grant", target_id=task.id,
                       metadata={"delegation_id": str(delegation.id), "max_budget_operations": max_budget_operations},
                       details={"scope": canonical(scope)})
    await audit.record(session, ctx, organization_id=org, event_type="credential.issued", target_type="credential",
                       target_id=credential.id, metadata={"agent_id": str(principal.agent_id), "purpose": "task", "task_grant_id": str(task.id)})
    return task, token


async def get_task_for_agent(session: AsyncSession, principal: AgentPrincipal, task_id: uuid.UUID, *, lock: bool = False) -> TaskGrant:
    stmt = select(TaskGrant).where(TaskGrant.id == task_id, TaskGrant.organization_id == principal.organization_id,
                                   TaskGrant.agent_id == principal.agent_id, TaskGrant.delegation_id == principal.delegation_id)
    if principal.purpose == "task":
        stmt = stmt.where(TaskGrant.id == principal.task_grant_id)  # a task credential sees only its own task
    row = await session.scalar(stmt.with_for_update() if lock else stmt)
    if row is None:
        raise ApiError("not_found")
    return row


async def finish_task(session: AsyncSession, org: uuid.UUID, task: TaskGrant, *, status: str, ctx: AuditContext) -> TaskGrant:
    if task.status != "active":
        raise ApiError("invalid_transition")
    task.status = status
    if status == "completed":
        task.completed_at = now()
    else:
        task.revoked_at = now()
    await session.execute(update(Credential).where(
        Credential.organization_id == org, Credential.task_grant_id == task.id, Credential.revoked_at.is_(None))
        .values(revoked_at=func.now()))
    await session.flush()
    await audit.record(session, ctx, organization_id=org, event_type=f"task.{status}", target_type="task_grant", target_id=task.id)
    return task
