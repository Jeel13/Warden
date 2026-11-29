"""Typed authorization context. The gateway will build these from trusted sources and the request.

Pure. Trusted inputs (principal, action, resource, boundaries, delegation, task) are separate from
agent-controlled ones (request). Delegation and task contexts have no defaults, so a caller cannot
accidentally omit them and thereby appear unrestricted."""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum

from app.policies.domain import Scalar

AGENT_TYPES = frozenset({"independent", "delegated"})
METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE"})
_ATTRIBUTE_NAME = re.compile(r"[a-z][a-z0-9_]{0,31}")
MAX_ENTRIES = 50
MAX_STRING = 512


class Applicability(StrEnum):
    NOT_APPLICABLE = "not_applicable"
    REQUIRED = "required"


class BoundaryKind(StrEnum):
    ORGANIZATION = "organization"
    AGENT_SCOPE = "agent_scope"
    CUSTOMER_ENTITLEMENT = "customer_entitlement"


BOUNDARY_ORDER = (BoundaryKind.ORGANIZATION, BoundaryKind.AGENT_SCOPE, BoundaryKind.CUSTOMER_ENTITLEMENT)


@dataclass(frozen=True)
class Principal:
    organization_id: str
    agent_id: str
    credential_id: str
    agent_type: str
    delegated_user_id: str | None = None


@dataclass(frozen=True)
class Action:
    service_id: str
    endpoint_id: str
    operation_id: str
    method: str


@dataclass(frozen=True)
class Resource:
    type: str
    id: str
    owner_id: str | None
    attributes: Mapping[str, Scalar]


@dataclass(frozen=True)
class RequestData:
    path: Mapping[str, str]
    query: Mapping[str, Scalar]
    body: Mapping[str, Scalar] | None


@dataclass(frozen=True)
class HardBoundary:
    kind: BoundaryKind
    satisfied: bool


@dataclass(frozen=True)
class DelegationContext:
    applicability: Applicability
    verified: bool = False
    user_id: str | None = None
    operation_allowed: bool = False


@dataclass(frozen=True)
class TaskContext:
    applicability: Applicability
    verified: bool = False
    task_id: str | None = None
    within_scope: bool = False


@dataclass(frozen=True)
class AuthorizationContext:
    principal: Principal
    action: Action
    resource: Resource | None
    request: RequestData
    boundaries: tuple[HardBoundary, ...]
    delegation: DelegationContext
    task: TaskContext


def _text(value: object) -> bool:
    return type(value) is str and 0 < len(value) <= MAX_STRING


def _scalar_map(value: object, name_pattern: re.Pattern[str]) -> bool:
    if not isinstance(value, Mapping) or len(value) > MAX_ENTRIES:
        return False
    for key, item in value.items():
        if type(key) is not str or not name_pattern.fullmatch(key):
            return False
        if type(item) not in (str, int, bool):  # exact types: no floats, no None, no subclasses
            return False
        if type(item) is str and len(item) > MAX_STRING:
            return False
    return True


def validate_context(ctx: object) -> str | None:
    """Return None if the context is well formed, otherwise a short internal reason."""
    if not isinstance(ctx, AuthorizationContext):
        return "context type"
    p, a, r, q = ctx.principal, ctx.action, ctx.resource, ctx.request
    if not isinstance(p, Principal) or not all(_text(x) for x in (p.organization_id, p.agent_id, p.credential_id)):
        return "principal"
    if type(p.agent_type) is not str or p.agent_type not in AGENT_TYPES:
        return "principal.agent_type"
    if p.delegated_user_id is not None and not _text(p.delegated_user_id):
        return "principal.delegated_user_id"
    if p.agent_type == "independent" and p.delegated_user_id is not None:
        return "independent agent with delegated user"
    if not isinstance(a, Action) or not all(_text(x) for x in (a.service_id, a.endpoint_id, a.operation_id)):
        return "action"
    if type(a.method) is not str or a.method not in METHODS:
        return "action.method"
    if r is not None:
        if not isinstance(r, Resource) or not _text(r.type) or not _text(r.id):
            return "resource"
        if r.owner_id is not None and not _text(r.owner_id):
            return "resource.owner_id"
        if not _scalar_map(r.attributes, _ATTRIBUTE_NAME):
            return "resource.attributes"
    if not isinstance(q, RequestData):
        return "request"
    if not isinstance(q.path, Mapping) or not _scalar_map(q.path, _ATTRIBUTE_NAME) or any(
        type(v) is not str for v in q.path.values()
    ):
        return "request.path"
    if not _scalar_map(q.query, _ATTRIBUTE_NAME):
        return "request.query"
    if q.body is not None and not _scalar_map(q.body, _ATTRIBUTE_NAME):
        return "request.body"

    if not isinstance(ctx.boundaries, tuple) or not all(isinstance(b, HardBoundary) for b in ctx.boundaries):
        return "boundaries"
    kinds = [b.kind for b in ctx.boundaries]
    if len(set(kinds)) != len(kinds) or any(type(b.satisfied) is not bool or b.kind not in BoundaryKind for b in ctx.boundaries):
        return "boundaries"

    d, t = ctx.delegation, ctx.task
    if not isinstance(d, DelegationContext) or d.applicability not in Applicability:
        return "delegation"
    if type(d.verified) is not bool or type(d.operation_allowed) is not bool:
        return "delegation"
    if d.user_id is not None and not _text(d.user_id):
        return "delegation.user_id"
    if d.applicability is Applicability.NOT_APPLICABLE and (d.verified or d.user_id or d.operation_allowed):
        return "delegation not applicable but populated"
    if not isinstance(t, TaskContext) or t.applicability not in Applicability:
        return "task"
    if type(t.verified) is not bool or type(t.within_scope) is not bool:
        return "task"
    if t.task_id is not None and not _text(t.task_id):
        return "task.task_id"
    if t.applicability is Applicability.NOT_APPLICABLE and (t.verified or t.task_id or t.within_scope):
        return "task not applicable but populated"
    # Delegated agents always need delegation. Independent agents never have it.
    if (p.agent_type == "delegated") != (d.applicability is Applicability.REQUIRED):
        return "delegation applicability does not match agent type"
    return None
