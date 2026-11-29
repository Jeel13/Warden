import itertools
import uuid

import pytest

from app.policies.context import BoundaryKind, DelegationContext, HardBoundary, RequestData, TaskContext
from app.policies.domain import DecisionKind, Effect
from app.policies.evaluator import EXPLANATIONS, evaluate
from tests.unit.policy_helpers import (
    AGENT, BOUNDS, ENTITLEMENT, NA, OTHER_AGENT, OWNER, REQ, C, allow, context, deny, policy, review,
)

ALLOW, DENY, REVIEW = DecisionKind.ALLOW, DecisionKind.DENY, DecisionKind.REVIEW


def decide(policies, **ctx):
    return evaluate(policies, context(**ctx))


def codes(d):
    return d.kind, d.reason_code


# ------------------------------------------------------------------ default deny, allow, deny
def test_default_denial_without_any_policy():
    assert codes(decide([])) == (DENY, "no_applicable_policy")


@pytest.mark.parametrize(
    "kwargs",
    [
        dict(agents=(OTHER_AGENT,)), dict(ops=("orders.read",)), dict(svc="svc-2"), dict(org="org-2"),
        dict(enabled=False), dict(agent_type="delegated"),
    ],
)
def test_policies_that_do_not_apply_never_grant(kwargs):
    assert codes(decide([policy([allow()], **kwargs)])) == (DENY, "no_applicable_policy")


def test_unconditional_allow_matches_and_records_evidence():
    p = policy([allow("open")], pid="p1", version=3)
    d = decide([p])
    assert codes(d) == (ALLOW, "allowed")
    assert [(m.policy_id, m.policy_version, m.rule_id, m.effect) for m in d.matched] == [("p1", 3, "open", Effect.ALLOW)]
    assert d.review_requirements == () and d.explanation == EXPLANATIONS["allowed"]


def test_conditional_allow_that_does_not_match_is_default_deny():
    assert codes(decide([policy([allow("a", C("request.body.currency", "eq", "USD"))], ops=("orders.refund",))],
                        body={"currency": "EUR"})) == (DENY, "no_matching_allow")


def test_deny_beats_allow_in_the_same_and_in_other_policies():
    assert codes(decide([policy([allow("a"), deny("d")])])) == (DENY, "explicit_deny")
    assert codes(decide([policy([allow("a")]), policy([deny("d")])])) == (DENY, "explicit_deny")


def test_deny_alone_and_non_matching_deny():
    assert codes(decide([policy([deny("d")])])) == (DENY, "explicit_deny")
    d = decide([policy([allow("a"), deny("d", C("request.body.currency", "eq", "XXX"))])], body={"currency": "USD"})
    assert codes(d) == (ALLOW, "allowed")


def test_deny_lists_all_matched_rules_as_evidence():
    d = decide([policy([allow("a"), deny("d"), review("r")], pid="p1")])
    assert [m.rule_id for m in d.matched] == ["a", "d", "r"]


# ------------------------------------------------------------------ review
def test_review_overrides_allow():
    d = decide([policy([allow("a"), review("r")], pid="p1", version=2)])
    assert codes(d) == (REVIEW, "review_required")
    assert [(m.policy_id, m.policy_version, m.rule_id) for m in d.review_requirements] == [("p1", 2, "r")]


def test_review_without_allow_is_denied():
    assert codes(decide([policy([review("r")])])) == (DENY, "no_matching_allow")
    # allow exists but does not match: still a denial, the review rule cannot authorize
    p = policy([allow("a", C("request.body.currency", "eq", "USD")), review("r")])
    assert codes(decide([p], body={"currency": "EUR"})) == (DENY, "no_matching_allow")


def test_deny_beats_review():
    assert codes(decide([policy([allow("a"), review("r"), deny("d")])])) == (DENY, "explicit_deny")


def test_non_matching_review_leaves_allow():
    p = policy([allow("a"), review("r", C("request.body.amount_cents", "gt", 5000))])
    assert codes(decide([p], body={"amount_cents": 100})) == (ALLOW, "allowed")


# ------------------------------------------------------------------ multiple policies and ordering
def test_allow_and_review_from_different_policies():
    a, r = policy([allow("a")], pid="a"), policy([review("r")], pid="b")
    assert codes(decide([a, r])) == (REVIEW, "review_required")
    assert codes(decide([r])) == (DENY, "no_matching_allow")


def test_decisions_are_identical_for_every_policy_order():
    ps = [policy([allow("a")], pid="p1"), policy([review("r")], pid="p2"), policy([allow("b"), review("r2")], pid="p3", version=4),
          policy([deny("d", C("request.body.currency", "eq", "XXX"))], pid="p4")]
    results = {repr(decide(list(order), body={"currency": "USD"})) for order in itertools.permutations(ps)}
    assert len(results) == 1


def test_evidence_order_is_policy_id_then_rule_position():
    ps = [policy([allow("z"), allow("a")], pid="b-policy"), policy([allow("m")], pid="a-policy")]
    d = decide(ps)
    assert [(m.policy_id, m.rule_id) for m in d.matched] == [("a-policy", "m"), ("b-policy", "z"), ("b-policy", "a")]


def test_policy_versions_are_reported():
    d = decide([policy([allow("a")], pid="p", version=7)])
    assert d.matched[0].policy_version == 7


def test_same_input_gives_identical_output_and_does_not_mutate_it():
    ps = [policy([allow("a"), review("r")])]
    c = context()
    assert evaluate(ps, c) == evaluate(ps, c) == evaluate(list(reversed(ps)), c)


# ------------------------------------------------------------------ disabled and targeting
def test_disabled_policies_grant_nothing_and_deny_nothing():
    assert codes(decide([policy([allow("a")], enabled=False)])) == (DENY, "no_applicable_policy")
    assert codes(decide([policy([allow("a")]), policy([deny("d")], enabled=False)])) == (ALLOW, "allowed")


def test_agent_type_restricts_but_never_selects():
    assert codes(decide([policy([allow("a")], agent_type="independent")])) == (ALLOW, "allowed")
    assert codes(decide([policy([allow("a")], agent_type="delegated")])) == (DENY, "no_applicable_policy")
    # a delegated agent that is not listed gets nothing even though the type matches
    p = policy([allow("a")], agents=(OTHER_AGENT,), agent_type="delegated")
    assert codes(decide([p], agent_type="delegated")) == (DENY, "no_applicable_policy")


def test_other_organizations_policies_are_ignored_even_if_otherwise_matching():
    assert codes(decide([policy([allow("a")], org="org-2")])) == (DENY, "no_applicable_policy")
    assert codes(decide([policy([allow("a")]), policy([deny("d")], org="org-2")])) == (ALLOW, "allowed")


# ------------------------------------------------------------------ resource ownership
def test_ownership_comparison_for_delegated_agents():
    p = policy([allow("owned", OWNER)], ops=("orders.read",), agent_type="delegated")
    assert codes(decide([p], agent_type="delegated", op="orders.read", method="GET", owner="user-1")) == (ALLOW, "allowed")
    assert codes(decide([p], agent_type="delegated", op="orders.read", method="GET", owner="user-2")) == (DENY, "no_matching_allow")


def test_missing_owner_or_resource_fails_closed_not_open():
    p = policy([allow("owned", OWNER)], ops=("orders.read",), agent_type="delegated")
    assert codes(decide([p], agent_type="delegated", op="orders.read", method="GET", owner=None)) == (DENY, "evaluation_error")
    assert codes(decide([p], agent_type="delegated", op="orders.read", method="GET", resource=False)) == (DENY, "evaluation_error")


def test_owner_equal_to_a_different_type_does_not_match():
    p = policy([allow("a", C("resource.attributes.code", "eq", 1))])
    assert codes(decide([p], attrs={"code": "1"})) == (DENY, "evaluation_error")


# ------------------------------------------------------------------ parameter thresholds and strict types
@pytest.mark.parametrize(
    "op,limit,amount,matches",
    [
        ("gt", 5000, 4999, False), ("gt", 5000, 5000, False), ("gt", 5000, 5001, True),
        ("gte", 5000, 4999, False), ("gte", 5000, 5000, True), ("gte", 5000, 5001, True),
        ("lt", 5000, 4999, True), ("lt", 5000, 5000, False), ("lt", 5000, 5001, False),
        ("lte", 5000, 4999, True), ("lte", 5000, 5000, True), ("lte", 5000, 5001, False),
        ("gt", 0, 0, False), ("gt", 0, 1, True), ("lt", 0, -1, True), ("gte", -5, -5, True),
    ],
)
def test_threshold_boundaries(op, limit, amount, matches):
    p = policy([allow("a"), review("r", C("request.body.amount_cents", op, limit))])
    expected = REVIEW if matches else ALLOW
    assert decide([p], body={"amount_cents": amount}).kind is expected


@pytest.mark.parametrize("bad", ["9000", True, False, "", "5001"])
def test_integer_comparisons_never_coerce(bad):
    p = policy([allow("a"), review("r", C("request.body.amount_cents", "gt", 5000))])
    assert codes(decide([p], body={"amount_cents": bad})) == (DENY, "evaluation_error")


def test_bool_is_not_an_integer_in_either_direction():
    p = policy([allow("a", C("request.body.flag", "eq", 1))])
    assert codes(decide([p], body={"flag": True})) == (DENY, "evaluation_error")
    p = policy([allow("a", C("request.body.flag", "eq", True))])
    assert codes(decide([p], body={"flag": 1})) == (DENY, "evaluation_error")
    assert codes(decide([p], body={"flag": True})) == (ALLOW, "allowed")


def test_float_and_null_inputs_make_the_context_invalid():
    p = policy([allow("a")])
    assert codes(decide([p], body={"amount_cents": 25.0})) == (DENY, "invalid_context")
    assert codes(decide([p], body={"amount_cents": None})) == (DENY, "invalid_context")


def test_in_and_not_in():
    p_in = policy([allow("a", C("request.body.currency", "in", ["USD", "EUR"]))])
    assert decide([p_in], body={"currency": "USD"}).kind is ALLOW
    assert codes(decide([p_in], body={"currency": "GBP"})) == (DENY, "no_matching_allow")
    assert codes(decide([p_in], body={"currency": 5})) == (DENY, "evaluation_error")
    p_not = policy([allow("a"), deny("d", C("request.body.currency", "not_in", ["USD"]))])
    assert codes(decide([p_not], body={"currency": "GBP"})) == (DENY, "explicit_deny")
    assert decide([p_not], body={"currency": "USD"}).kind is ALLOW


def test_eq_neq_and_path_parameters():
    p = policy([allow("a", C("request.path.order_id", "eq", "1042"), C("action.method", "neq", "DELETE"))])
    assert decide([p], path={"order_id": "1042"}).kind is ALLOW
    assert codes(decide([p], path={"order_id": "1043"})) == (DENY, "no_matching_allow")


# ------------------------------------------------------------------ missing fields and exists
def test_absent_field_is_an_error_not_null_or_false():
    p = policy([allow("a"), review("r", C("request.body.amount_cents", "gt", 5000))])
    assert codes(decide([p], body={})) == (DENY, "evaluation_error")
    assert codes(decide([p], body=None)) == (DENY, "evaluation_error")
    p = policy([allow("a", C("request.body.flag", "eq", False))])
    assert codes(decide([p], body={})) == (DENY, "evaluation_error")  # absent is not False
    p = policy([deny("d", C("request.body.flag", "neq", True))])
    assert codes(decide([p], body={})) == (DENY, "evaluation_error")  # absent is not "not equal"


def test_exists_semantics_including_falsy_values():
    exists = lambda v: policy([allow("a", C("request.body.n", "exists", v))])  # noqa: E731
    assert decide([exists(True)], body={"n": 0}).kind is ALLOW
    assert decide([exists(True)], body={"n": False}).kind is ALLOW
    assert decide([exists(True)], body={"n": ""}).kind is ALLOW
    assert codes(decide([exists(True)], body={})) == (DENY, "no_matching_allow")
    assert decide([exists(False)], body={}).kind is ALLOW
    assert decide([exists(False)], body=None).kind is ALLOW
    assert codes(decide([exists(False)], body={"n": 1})) == (DENY, "no_matching_allow")
    assert decide([policy([allow("a", C("resource.owner_id", "exists", False))])], owner=None).kind is ALLOW


def test_guard_conditions_short_circuit_before_missing_fields():
    guarded = policy([allow("a"), review("r", C("action.operation_id", "eq", "orders.refund"),
                                         C("request.body.amount_cents", "gt", 5000))], ops=("orders.read", "orders.refund"))
    assert decide([guarded], op="orders.read", body=None).kind is ALLOW
    assert decide([guarded], op="orders.refund", body={"amount_cents": 9000}).kind is REVIEW
    assert codes(decide([guarded], op="orders.refund", body=None)) == (DENY, "evaluation_error")


def test_one_unevaluable_rule_denies_even_when_an_allow_matches():
    p = policy([allow("a"), deny("d", C("request.body.amount_cents", "gt", 1))])
    assert codes(decide([p], body=None)) == (DENY, "evaluation_error")
    good, broken = policy([allow("a")]), policy([deny("d", C("request.query.x", "eq", "y"))])
    assert codes(decide([good, broken])) == (DENY, "evaluation_error")


def test_stored_policies_with_unsupported_fields_fail_closed():
    from app.policies.domain import Condition, Operator, Policy, PolicyTarget, Rule
    bogus = Policy("p", "org-1", "svc-1", 1, True, PolicyTarget(frozenset({AGENT}), frozenset({"orders.refund"})),
                   (Rule("r", Effect.ALLOW, (Condition("principal.credential_id", Operator.EQ, "x"),)),))
    assert codes(decide([bogus])) == (DENY, "evaluation_error")
    not_trusted = Policy("p", "org-1", "svc-1", 1, True, PolicyTarget(frozenset({AGENT}), frozenset({"orders.refund"})),
                         (Rule("r", Effect.ALLOW, (Condition("resource.owner_id", Operator.EQ, None, "request.body.x"),)),))
    assert codes(decide([not_trusted], body={"x": "user-1"})) == (DENY, "evaluation_error")
    assert codes(evaluate(["not a policy"], context())) == (DENY, "invalid_context")


# ------------------------------------------------------------------ delegation, boundaries, tasks
ALLOW_ALL = [policy([allow("a")], ops=("orders.refund",))]


def delegated(**kw):
    return decide(ALLOW_ALL, agent_type="delegated", **kw)


def test_delegated_agent_with_verified_delegation_is_evaluated_normally():
    assert codes(delegated()) == (ALLOW, "allowed")


@pytest.mark.parametrize(
    "delegation,code",
    [
        (DelegationContext(REQ, False, "user-1", True), "delegation_required"),    # unverified
        (DelegationContext(REQ, True, None, True), "delegation_required"),         # verified but no customer
        (DelegationContext(REQ, True, "someone-else", True), "delegation_required"),  # customer mismatch
        (DelegationContext(REQ, True, "user-1", False), "delegation_scope"),       # operation outside delegation
        (DelegationContext(NA), "invalid_context"),                                # delegated agent with no delegation
    ],
)
def test_delegated_agents_fail_closed_without_verified_delegation(delegation, code):
    assert codes(delegated(delegation=delegation)) == (DENY, code)


def test_independent_agent_cannot_present_delegation():
    assert codes(decide(ALLOW_ALL, delegation=DelegationContext(REQ, True, "u", True))) == (DENY, "invalid_context")


def test_delegated_agent_without_an_identity_is_invalid():
    from app.policies.context import Principal
    c = context(agent_type="delegated")
    broken = type(c)(principal=Principal("org-1", AGENT, "c", "delegated", None), action=c.action, resource=c.resource,
                     request=c.request, boundaries=c.boundaries, delegation=DelegationContext(REQ, True, "user-1", True), task=c.task)
    assert codes(evaluate(ALLOW_ALL, broken)) == (DENY, "delegation_required")


@pytest.mark.parametrize(
    "boundaries,code",
    [
        (BOUNDS[:1], "boundary_missing"), (BOUNDS[1:], "boundary_missing"), ((), "boundary_missing"),
        ((HardBoundary(BoundaryKind.ORGANIZATION, False), BOUNDS[1]), "boundary_organization"),
        ((BOUNDS[0], HardBoundary(BoundaryKind.AGENT_SCOPE, False)), "boundary_agent_scope"),
        # both fail: the reported code follows the fixed boundary order
        ((HardBoundary(BoundaryKind.AGENT_SCOPE, False), HardBoundary(BoundaryKind.ORGANIZATION, False)), "boundary_organization"),
    ],
)
def test_independent_hard_boundaries_cannot_be_overridden_by_allow_rules(boundaries, code):
    assert codes(decide(ALLOW_ALL, boundaries=boundaries)) == (DENY, code)


def test_customer_entitlement_is_required_and_enforced_for_delegation():
    assert codes(delegated(boundaries=BOUNDS)) == (DENY, "boundary_missing")
    assert codes(delegated(boundaries=BOUNDS + (HardBoundary(BoundaryKind.CUSTOMER_ENTITLEMENT, False),))) == (
        DENY, "boundary_customer_entitlement")
    # a boundary supplied but unsatisfied is enforced even where it is optional
    assert codes(decide(ALLOW_ALL, boundaries=BOUNDS + (HardBoundary(BoundaryKind.CUSTOMER_ENTITLEMENT, False),))) == (
        DENY, "boundary_customer_entitlement")


def test_boundaries_win_over_deny_evidence_and_allow_rules():
    d = decide([policy([allow("a"), deny("d")])], boundaries=(HardBoundary(BoundaryKind.ORGANIZATION, False), BOUNDS[1]))
    assert codes(d) == (DENY, "boundary_organization") and d.matched == ()


def test_task_requirements():
    ok = TaskContext(REQ, True, "task-1", True)
    assert codes(decide(ALLOW_ALL, task=ok)) == (ALLOW, "allowed")
    assert codes(decide(ALLOW_ALL, task=TaskContext(REQ, False, "task-1", True))) == (DENY, "task_required")
    assert codes(decide(ALLOW_ALL, task=TaskContext(REQ, True, None, True))) == (DENY, "task_required")
    assert codes(decide(ALLOW_ALL, task=TaskContext(REQ, True, "task-1", False))) == (DENY, "task_scope")
    assert codes(decide(ALLOW_ALL, task=TaskContext(NA))) == (ALLOW, "allowed")  # explicitly not applicable
    assert codes(decide(ALLOW_ALL, task=TaskContext(NA, True, "t", True))) == (DENY, "invalid_context")


def test_review_cannot_override_boundaries_or_denials():
    p = policy([allow("a"), review("r")])
    assert codes(decide([p], boundaries=(HardBoundary(BoundaryKind.AGENT_SCOPE, False), BOUNDS[0]))) == (DENY, "boundary_agent_scope")
    assert codes(decide([p], task=TaskContext(REQ))) == (DENY, "task_required")


# ------------------------------------------------------------------ safe output
def test_decisions_expose_no_resource_values():
    secret = "owner-SECRET-value-9"
    p = policy([allow("a", C("resource.owner_id", "eq", secret)), review("r", C("request.body.note", "eq", "n-SECRET"))])
    d = decide([p], owner=secret, body={"note": "n-SECRET"})
    text = repr(d)
    assert secret not in text and "n-SECRET" not in text
    assert d.explanation in EXPLANATIONS.values()


def test_every_reason_code_has_a_fixed_explanation():
    for code in ("allowed", "review_required", "invalid_context", "boundary_missing", "boundary_organization",
                 "boundary_agent_scope", "boundary_customer_entitlement", "delegation_required", "delegation_scope",
                 "task_required", "task_scope", "explicit_deny", "no_applicable_policy", "no_matching_allow", "evaluation_error"):
        assert code in EXPLANATIONS


def test_decision_objects_are_immutable():
    d = decide([policy([allow("a")])])
    with pytest.raises(Exception):
        d.kind = DENY  # type: ignore[misc]


# ------------------------------------------------------------------ delegation is checked before the entitlement boundary
UNVERIFIED = DelegationContext(REQ, False, None, False)
ENT_FALSE = HardBoundary(BoundaryKind.CUSTOMER_ENTITLEMENT, False)


@pytest.mark.parametrize(
    "boundaries",
    [BOUNDS + (ENT_FALSE,), BOUNDS],  # entitlement unsatisfied, or not supplied at all
)
def test_delegated_request_without_verified_delegation_reports_the_precise_cause(boundaries):
    from app.policies.context import Principal
    c = context(agent_type="delegated", boundaries=boundaries)
    c = type(c)(principal=Principal("org-1", AGENT, "c", "delegated", None), action=c.action, resource=c.resource,
                request=c.request, boundaries=boundaries, delegation=UNVERIFIED, task=c.task)
    d = evaluate(ALLOW_ALL, c)
    assert codes(d) == (DENY, "delegation_required") and d.matched == ()


def test_unverified_delegation_denies_even_with_a_satisfied_entitlement_and_allow_all():
    from app.policies.context import Principal
    c = context(agent_type="delegated")
    c = type(c)(principal=Principal("org-1", AGENT, "c", "delegated", None), action=c.action, resource=c.resource,
                request=c.request, boundaries=BOUNDS + (ENTITLEMENT,), delegation=UNVERIFIED, task=c.task)
    assert codes(evaluate(ALLOW_ALL, c)) == (DENY, "delegation_required")


def test_organization_and_agent_scope_still_win_over_delegation_failures():
    from app.policies.context import Principal
    c = context(agent_type="delegated")
    broken = (HardBoundary(BoundaryKind.ORGANIZATION, False), BOUNDS[1], ENT_FALSE)
    c = type(c)(principal=Principal("org-1", AGENT, "c", "delegated", None), action=c.action, resource=c.resource,
                request=c.request, boundaries=broken, delegation=UNVERIFIED, task=c.task)
    assert codes(evaluate(ALLOW_ALL, c)) == (DENY, "boundary_organization")


def test_entitlement_is_not_required_for_independent_agents_but_enforced_when_supplied():
    assert codes(decide(ALLOW_ALL, boundaries=BOUNDS)) == (ALLOW, "allowed")
    assert codes(decide(ALLOW_ALL, boundaries=BOUNDS + (ENT_FALSE,))) == (DENY, "boundary_customer_entitlement")


def test_applicable_policy_versions_is_sorted_and_respects_applicability():
    from app.policies.evaluator import applicable_policy_versions
    ps = [policy([allow("a")], pid="b", version=2), policy([allow("a")], pid="a", version=5),
          policy([allow("a")], pid="c", enabled=False), policy([allow("a")], pid="d", ops=("orders.read",))]
    assert applicable_policy_versions(ps, context()) == (("a", 5), ("b", 2))
    assert applicable_policy_versions(list(reversed(ps)), context()) == (("a", 5), ("b", 2))
