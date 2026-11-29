"""Delegation and task scopes. Pure: standard library only.

A scope is a set of operations, resource constraints (resource type -> allowed identifiers) and limits.
Scopes only ever restrict. A task scope must narrow its delegation's scope."""

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

MAX_OPERATIONS = 20
MAX_CONSTRAINT_TYPES = 5
MAX_CONSTRAINT_IDS = 20
MAX_LIMIT_CENTS = 100_000_000
_OPERATION = re.compile(r"[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+")
_TYPE = re.compile(r"[a-z][a-z0-9_]{1,31}")
_IDENT = re.compile(r"[A-Za-z0-9_-]{1,64}")
LIMIT_KEYS = ("budget_cents", "max_amount_cents")


class ScopeError(ValueError):
    """`path` is structural (never input text)."""

    def __init__(self, path: str, reason: str) -> None:
        super().__init__(f"{path}: {reason}")
        self.path, self.reason = path, reason

    @property
    def detail(self) -> str:
        return f"{self.path}: {self.reason}"


@dataclass(frozen=True)
class Limits:
    budget_cents: int | None = None
    max_amount_cents: int | None = None


@dataclass(frozen=True)
class Scope:
    operations: tuple[str, ...]
    resource_constraints: Mapping[str, tuple[str, ...]]
    limits: Limits


def _limit(value: Any, path: str) -> int:
    if type(value) is not int or not 1 <= value <= MAX_LIMIT_CENTS:  # bool, float and strings are rejected
        raise ScopeError(path, f"must be an integer from 1 to {MAX_LIMIT_CENTS}")
    return value


def parse_scope(raw: Any) -> Scope:
    if type(raw) is not dict or set(raw) - {"operations", "resource_constraints", "limits"} or "operations" not in raw:
        raise ScopeError("scope", "must be an object with operations, optional resource_constraints and limits")
    ops = raw["operations"]
    if type(ops) is not list or not 1 <= len(ops) <= MAX_OPERATIONS:
        raise ScopeError("operations", f"must be a list of 1 to {MAX_OPERATIONS} operations")
    if any(type(o) is not str or not _OPERATION.fullmatch(o) for o in ops) or len(set(ops)) != len(ops):
        raise ScopeError("operations", "must contain distinct operation IDs")
    constraints_raw = raw.get("resource_constraints", {})
    if type(constraints_raw) is not dict or len(constraints_raw) > MAX_CONSTRAINT_TYPES:
        raise ScopeError("resource_constraints", "must map resource types to identifier lists")
    constraints: dict[str, tuple[str, ...]] = {}
    for rtype, ids in constraints_raw.items():
        if type(rtype) is not str or not _TYPE.fullmatch(rtype):
            raise ScopeError("resource_constraints", "contains an invalid resource type")
        if type(ids) is not list or not 1 <= len(ids) <= MAX_CONSTRAINT_IDS or len(set(map(str, ids))) != len(ids):
            raise ScopeError(f"resource_constraints.{rtype}", f"must be a list of 1 to {MAX_CONSTRAINT_IDS} distinct identifiers")
        if any(type(i) is not str or not _IDENT.fullmatch(i) for i in ids):
            raise ScopeError(f"resource_constraints.{rtype}", "contains an invalid identifier")
        constraints[rtype] = tuple(sorted(ids))
    limits_raw = raw.get("limits", {})
    if type(limits_raw) is not dict or set(limits_raw) - set(LIMIT_KEYS):
        raise ScopeError("limits", "may contain only budget_cents and max_amount_cents")
    limits = Limits(**{k: _limit(v, f"limits.{k}") for k, v in limits_raw.items()})
    return Scope(tuple(sorted(ops)), dict(sorted(constraints.items())), limits)


def canonical(scope: Scope) -> dict[str, Any]:
    limits = {k: getattr(scope.limits, k) for k in LIMIT_KEYS if getattr(scope.limits, k) is not None}
    return {"operations": list(scope.operations),
            "resource_constraints": {k: list(v) for k, v in scope.resource_constraints.items()}, "limits": limits}


def scope_hash(scope: Scope, *, agent_id: str, service_id: str, ttl_seconds: int) -> str:
    """Binds the exact displayed request: scope, agent, service and lifetime."""
    payload = {"scope": canonical(scope), "agent_id": agent_id, "service_id": service_id, "ttl_seconds": ttl_seconds}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def constraint_allows(constraints: Mapping[str, Any], resource_type: str | None, resource_id: str | None) -> bool:
    """A constrained resource type must have its identifier listed. Unconstrained types are not restricted."""
    if resource_type is None or resource_type not in constraints:
        return True
    return resource_id is not None and resource_id in constraints[resource_type]


def check_narrows(parent: Scope, child: Scope, *, parent_remaining_budget: int | None) -> None:
    """Raise ScopeError if `child` would grant anything `parent` does not."""
    if not set(child.operations) <= set(parent.operations):
        raise ScopeError("operations", "exceeds the delegation")
    for rtype, ids in parent.resource_constraints.items():
        if rtype not in child.resource_constraints or not set(child.resource_constraints[rtype]) <= set(ids):
            raise ScopeError(f"resource_constraints.{rtype}", "exceeds the delegation")
    for key in LIMIT_KEYS:
        mine, theirs = getattr(child.limits, key), getattr(parent.limits, key)
        if mine is not None and (theirs is None or mine > theirs):
            raise ScopeError(f"limits.{key}", "exceeds the delegation")
    if child.limits.budget_cents is not None and parent_remaining_budget is not None and child.limits.budget_cents > parent_remaining_budget:
        raise ScopeError("limits.budget_cents", "exceeds the delegation's remaining budget")
