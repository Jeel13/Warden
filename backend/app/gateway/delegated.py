"""Delegated authority for one gateway request: loaded from stored state, never assumed.

Produces the evaluator's delegation, task and customer-entitlement inputs, plus the snapshots needed for
budget eligibility. A bootstrap credential, a missing or inactive delegation, a different service or agent,
or a task outside its scope all yield unverified or out-of-scope inputs, so the evaluator denies."""

import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.delegation.models import Delegation, EndpointControl, ExternalUser, TaskGrant
from app.delegation.scope import constraint_allows
from app.identity.authenticator import AgentPrincipal
from app.policies.context import Applicability, DelegationContext, TaskContext
from app.services.lookup import Route


@dataclass(frozen=True)
class Control:
    requires_task: bool
    budget_field: str | None
    no_effect_statuses: frozenset[int]


@dataclass(frozen=True)
class Budget:
    budget_cents: int | None
    used_cents: int
    max_amount_cents: int | None
    max_operations: int | None = None
    operations_used: int = 0


@dataclass(frozen=True)
class Authority:
    delegation: DelegationContext
    task: TaskContext
    subject: str | None  # the verified customer subject, only when the delegation is verified
    delegation_id: uuid.UUID | None
    task_grant_id: uuid.UUID | None
    delegation_budget: Budget | None
    task_budget: Budget | None


async def load_control(session: AsyncSession, principal: AgentPrincipal, route: Route) -> Control | None:
    row = await session.scalar(select(EndpointControl).where(
        EndpointControl.organization_id == principal.organization_id, EndpointControl.endpoint_id == route.endpoint.endpoint_id))
    if row is None:
        return None
    return Control(row.requires_task, row.budget_field, frozenset(row.no_effect_statuses))


def resource_key(route: Route, path_params: dict[str, str]) -> tuple[str | None, str | None]:
    config = route.endpoint.resource_context
    if not config:
        return None, None
    return config["resource_type"], path_params.get(config["id_param"])


async def load_authority(
    session: AsyncSession, principal: AgentPrincipal, route: Route, path_params: dict[str, str], control: Control | None
) -> Authority:
    task_required = (control is not None and control.requires_task) or principal.purpose == "task"
    unverified_task = TaskContext(Applicability.REQUIRED) if task_required else TaskContext(Applicability.NOT_APPLICABLE)
    unverified = Authority(DelegationContext(Applicability.REQUIRED), unverified_task, None, None, None, None, None)
    if principal.purpose not in ("delegated", "task") or principal.delegation_id is None:
        return unverified  # bootstrap credentials never carry customer authority

    now = datetime.now(UTC)
    row = (await session.execute(
        select(Delegation, ExternalUser.subject)
        .join(ExternalUser, (ExternalUser.id == Delegation.external_user_id) & (ExternalUser.organization_id == Delegation.organization_id))
        .where(Delegation.id == principal.delegation_id, Delegation.organization_id == principal.organization_id)
    )).first()
    if row is None:
        return unverified
    delegation, subject = row
    verified = (delegation.status == "active" and delegation.expires_at > now and delegation.agent_id == principal.agent_id
                and delegation.service_id == route.service.id)
    if not verified:
        return unverified
    rtype, rid = resource_key(route, path_params)
    operation = route.endpoint.operation_id
    allowed = operation in delegation.operations and constraint_allows(delegation.resource_constraints, rtype, rid)
    delegation_ctx = DelegationContext(Applicability.REQUIRED, verified=True, user_id=subject, operation_allowed=allowed)
    delegation_budget = Budget(delegation.budget_cents, delegation.budget_used_cents, delegation.max_amount_cents)

    task_ctx, task_budget = unverified_task, None
    if principal.purpose == "task" and principal.task_grant_id is not None:
        task = await session.scalar(select(TaskGrant).where(
            TaskGrant.id == principal.task_grant_id, TaskGrant.organization_id == principal.organization_id))
        task_ok = (task is not None and task.status == "active" and task.expires_at > now
                   and task.delegation_id == delegation.id and task.service_id == route.service.id)
        if task_ok:
            within = operation in task.operations and constraint_allows(task.resource_constraints, rtype, rid)
            task_ctx = TaskContext(Applicability.REQUIRED, verified=True, task_id=str(task.id), within_scope=within)
            task_budget = Budget(task.budget_cents, task.budget_used_cents, task.max_amount_cents,
                                 task.max_budget_operations, task.budget_operations_used)
    return Authority(delegation_ctx, task_ctx, subject, delegation.id,
                     principal.task_grant_id if task_budget is not None else None, delegation_budget, task_budget)


def budget_problem(amount: int, budget: Budget | None, *, needs_operations: bool) -> str | None:
    """Pure eligibility check used before REVIEW and before reserving. The reservation re-checks under locks."""
    if budget is None:
        return "budget_unavailable"
    if budget.max_amount_cents is None or budget.budget_cents is None:
        return "budget_unavailable"  # budget-consuming operations need explicit limits
    if amount > budget.max_amount_cents:
        return "amount_limit_exceeded"
    if budget.used_cents + amount > budget.budget_cents:
        return "budget_exceeded"
    if needs_operations and (budget.max_operations is None or budget.operations_used + 1 > budget.max_operations):
        return "task_operations_exhausted"
    return None


def idempotency_scope(principal: AgentPrincipal, authority: Authority, operation_id: str, client_key: str) -> str:
    """One logical operation per (organization, agent, delegation, operation, client key).

    The task is deliberately not part of the scope: retrying the same logical refund through a different task
    credential must be recognized as the same operation (duplicate or conflict), never executed again. A
    legitimately new operation uses a new key."""
    raw = f"{principal.organization_id}:{principal.agent_id}:{authority.delegation_id}:{operation_id}:{client_key}"
    return hashlib.sha256(raw.encode()).hexdigest()


def legacy_idempotency_scope(principal: AgentPrincipal, authority: Authority, operation_id: str, client_key: str,
                             task_grant_id: uuid.UUID | None) -> str:
    """The Specification 06 scope, which included the task. Reservations created before the Specification 07
    upgrade carry it, and their client keys are not stored, so they cannot be migrated. Duplicate checks look it
    up for every task of the same delegation that holds a reservation (see `legacy_idempotency_scopes`), so a
    retry of such an operation is recognized and never executed again, through the same task or another one."""
    raw = f"{principal.organization_id}:{principal.agent_id}:{authority.delegation_id}:{task_grant_id or '-'}:{operation_id}:{client_key}"
    return hashlib.sha256(raw.encode()).hexdigest()


def legacy_idempotency_scopes(principal: AgentPrincipal, authority: Authority, operation_id: str, client_key: str,
                              task_grant_ids) -> tuple[str, ...]:
    """Legacy scopes for the no-task form, the current task and every task of this delegation with a reservation.
    The set is bounded by the delegation's own reservations."""
    tasks = {None, authority.task_grant_id, *task_grant_ids}
    return tuple(sorted(legacy_idempotency_scope(principal, authority, operation_id, client_key, t) for t in tasks))


def request_hash(operation_id: str, path_params: dict[str, str], body: dict | None) -> str:
    payload = {"operation": operation_id, "path": path_params, "body": body}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
