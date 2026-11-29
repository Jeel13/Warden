"""Pure policy domain types. Standard library only."""

from dataclasses import dataclass
from enum import StrEnum

Scalar = str | int | bool


class Effect(StrEnum):
    ALLOW = "allow"
    DENY = "deny"
    REVIEW = "review"


class Operator(StrEnum):
    EQ = "eq"
    NEQ = "neq"
    GT = "gt"
    GTE = "gte"
    LT = "lt"
    LTE = "lte"
    IN = "in"
    NOT_IN = "not_in"
    EXISTS = "exists"


ORDERING_OPERATORS = frozenset({Operator.GT, Operator.GTE, Operator.LT, Operator.LTE})
COMPARISON_OPERATORS = frozenset({Operator.EQ, Operator.NEQ}) | ORDERING_OPERATORS
LIST_OPERATORS = frozenset({Operator.IN, Operator.NOT_IN})


@dataclass(frozen=True)
class Condition:
    field: str
    op: Operator
    # literal operand: a scalar, a tuple of scalars (in / not_in) or a bool (exists)
    value: Scalar | tuple[Scalar, ...] | None = None
    value_from: str | None = None


@dataclass(frozen=True)
class Rule:
    id: str
    effect: Effect
    conditions: tuple[Condition, ...]


@dataclass(frozen=True)
class PolicyTarget:
    agent_ids: frozenset[str]
    operation_ids: frozenset[str]
    agent_type: str | None = None  # a restriction only, never a selector


@dataclass(frozen=True)
class Policy:
    id: str
    organization_id: str
    service_id: str
    version: int
    enabled: bool
    target: PolicyTarget
    rules: tuple[Rule, ...]


class DecisionKind(StrEnum):
    ALLOW = "ALLOW"
    DENY = "DENY"
    REVIEW = "REVIEW"


@dataclass(frozen=True)
class MatchedRule:
    policy_id: str
    policy_version: int
    rule_id: str
    effect: Effect


@dataclass(frozen=True)
class Decision:
    kind: DecisionKind
    reason_code: str
    explanation: str
    matched: tuple[MatchedRule, ...] = ()
    review_requirements: tuple[MatchedRule, ...] = ()
