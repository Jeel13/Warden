"""Pure, deterministic policy evaluator.

No I/O, no logging, no framework or database imports. Identical inputs give identical decisions,
including evidence order. Authorization is deny-by-default: the only path to ALLOW or REVIEW needs
valid context, satisfied hard boundaries, no error, no matching deny, and at least one matching allow.
Hard boundaries run first and independently of policy rules, so no rule can widen them."""

from collections.abc import Iterable

from app.policies.context import Applicability, AuthorizationContext, BoundaryKind, validate_context
from app.policies.domain import (
    Condition, Decision, DecisionKind, Effect, MatchedRule, Operator, Policy, Rule,
)
from app.policies.fields import MISSING, field_spec, lookup

EXPLANATIONS = {
    "allowed": "An applicable allow rule matched and no deny or review rule did.",
    "review_required": "The operation is allowed but a matching rule requires human review.",
    "invalid_context": "The authorization context was invalid.",
    "boundary_missing": "A required authorization boundary was not provided.",
    "boundary_organization": "The organization boundary was not satisfied.",
    "boundary_agent_scope": "The agent scope boundary was not satisfied.",
    "boundary_customer_entitlement": "The verified customer entitlement boundary was not satisfied.",
    "delegation_required": "Verified delegation is required and was not established.",
    "delegation_scope": "The delegation does not cover this operation.",
    "task_required": "A verified task is required and was not established.",
    "task_scope": "The task does not cover this operation.",
    "explicit_deny": "A matching deny rule applies.",
    "no_applicable_policy": "No enabled policy applies to this agent and operation.",
    "no_matching_allow": "No allow rule matched.",
    "evaluation_error": "A rule could not be evaluated, so the request was denied.",
}


class _EvaluationError(Exception):
    pass


def _decision(kind: DecisionKind, code: str, matched: tuple[MatchedRule, ...] = (),
              reviews: tuple[MatchedRule, ...] = ()) -> Decision:
    return Decision(kind, code, EXPLANATIONS[code], matched, reviews)


def _deny(code: str, matched: tuple[MatchedRule, ...] = ()) -> Decision:
    return _decision(DecisionKind.DENY, code, matched)


def _hard_boundary_failure(ctx: AuthorizationContext) -> str | None:
    present = {b.kind: b.satisfied for b in ctx.boundaries}
    if not {BoundaryKind.ORGANIZATION, BoundaryKind.AGENT_SCOPE} <= present.keys():
        return "boundary_missing"
    for kind in (BoundaryKind.ORGANIZATION, BoundaryKind.AGENT_SCOPE):
        if present[kind] is not True:
            return f"boundary_{kind.value}"

    # Delegation is checked before the customer-entitlement boundary, so a delegated request without
    # verified delegation reports the precise cause instead of an unsatisfied entitlement.
    d = ctx.delegation
    if d.applicability is Applicability.REQUIRED:
        if not d.verified or not d.user_id or d.user_id != ctx.principal.delegated_user_id:
            return "delegation_required"
        if not d.operation_allowed:
            return "delegation_scope"
    entitlement = present.get(BoundaryKind.CUSTOMER_ENTITLEMENT)
    if entitlement is None:
        if d.applicability is Applicability.REQUIRED:
            return "boundary_missing"  # required for delegated agents, not applicable otherwise
    elif entitlement is not True:
        return f"boundary_{BoundaryKind.CUSTOMER_ENTITLEMENT.value}"  # enforced whenever it is supplied
    t = ctx.task
    if t.applicability is Applicability.REQUIRED:
        if not t.verified or not t.task_id:
            return "task_required"
        if not t.within_scope:
            return "task_scope"
    return None


def _applicable(policy: Policy, ctx: AuthorizationContext) -> bool:
    return (
        policy.enabled is True
        and policy.organization_id == ctx.principal.organization_id  # organization isolation
        and policy.service_id == ctx.action.service_id
        and ctx.principal.agent_id in policy.target.agent_ids
        and ctx.action.operation_id in policy.target.operation_ids
        and (policy.target.agent_type is None or policy.target.agent_type == ctx.principal.agent_type)
    )


def _holds(condition: Condition, ctx: AuthorizationContext) -> bool:
    spec = field_spec(condition.field)
    if spec is None:
        raise _EvaluationError  # a stored policy referenced an unsupported field
    actual = lookup(ctx, spec)
    op = condition.op

    if op is Operator.EXISTS:
        if type(condition.value) is not bool:
            raise _EvaluationError
        return (actual is not MISSING) is condition.value
    if actual is MISSING:
        raise _EvaluationError  # absent field: never treated as null or false

    if condition.value_from is not None:
        ref = field_spec(condition.value_from)
        if ref is None or not ref.trusted:
            raise _EvaluationError
        operand = lookup(ctx, ref)
        if operand is MISSING:
            raise _EvaluationError
    else:
        operand = condition.value

    if op in (Operator.IN, Operator.NOT_IN):
        if not isinstance(operand, tuple) or not operand or any(type(x) is not type(actual) for x in operand):
            raise _EvaluationError
        return (actual in operand) is (op is Operator.IN)
    if type(actual) not in (str, int, bool) or type(actual) is not type(operand):
        raise _EvaluationError  # strict: no coercion between str, int, bool
    if op is Operator.EQ:
        return actual == operand
    if op is Operator.NEQ:
        return actual != operand
    if type(actual) is not int:
        raise _EvaluationError  # ordering is defined for integers only
    return {Operator.GT: actual > operand, Operator.GTE: actual >= operand,
            Operator.LT: actual < operand, Operator.LTE: actual <= operand}[op]


def _rule_matches(rule: Rule, ctx: AuthorizationContext) -> bool:
    for condition in rule.conditions:  # AND, left to right, short-circuit
        if not _holds(condition, ctx):
            return False
    return True


def applicable_policy_versions(policies: Iterable[Policy], ctx: AuthorizationContext) -> tuple[tuple[str, int], ...]:
    """The (policy ID, version) pairs that apply to this context, sorted. Pure; decision logic is unchanged.

    Used to detect policy changes between an approval's creation and its execution."""
    return tuple(sorted((p.id, p.version) for p in policies if isinstance(p, Policy) and _applicable(p, ctx)))


def evaluate(policies: Iterable[Policy], ctx: AuthorizationContext) -> Decision:
    if validate_context(ctx) is not None:
        return _deny("invalid_context")
    policy_list = list(policies)
    if not all(isinstance(p, Policy) for p in policy_list):
        return _deny("invalid_context")

    failure = _hard_boundary_failure(ctx)
    if failure is not None:
        return _deny(failure)

    applicable = sorted((p for p in policy_list if _applicable(p, ctx)), key=lambda p: (p.id, p.version))
    matches: list[MatchedRule] = []
    try:
        for policy in applicable:
            for rule in policy.rules:
                if _rule_matches(rule, ctx):
                    matches.append(MatchedRule(policy.id, policy.version, rule.id, rule.effect))
    except _EvaluationError:
        return _deny("evaluation_error")

    evidence = tuple(matches)
    if any(m.effect is Effect.DENY for m in matches):
        return _deny("explicit_deny", evidence)
    if not applicable:
        return _deny("no_applicable_policy")
    if not any(m.effect is Effect.ALLOW for m in matches):
        return _deny("no_matching_allow", evidence)
    reviews = tuple(m for m in matches if m.effect is Effect.REVIEW)
    if reviews:
        return _decision(DecisionKind.REVIEW, "review_required", evidence, reviews)
    return _decision(DecisionKind.ALLOW, "allowed", evidence)
