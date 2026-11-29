"""Property tests for the authorization invariants. Hypothesis draws small, always-valid policies."""

import dataclasses
import uuid

from hypothesis import given, settings
from hypothesis import strategies as st

from app.policies.context import BoundaryKind, HardBoundary
from app.policies.domain import DecisionKind, Effect
from app.policies.evaluator import evaluate
from tests.unit.policy_helpers import AGENT, BOUNDS, C, context, policy

SETTINGS = settings(max_examples=200, deadline=None)

CONDITIONS = [
    C("request.body.amount_cents", "gt", 5000), C("request.body.amount_cents", "lte", 5000),
    C("request.body.currency", "in", ["USD", "EUR"]), C("request.body.flag", "exists", True),
    C("resource.owner_id", "eq", "user-1"), C("resource.owner_id", "neq", "user-1"),
    C("action.method", "eq", "POST"), C("principal.agent_type", "eq", "independent"),
    C("resource.attributes.status", "eq", "delivered"), C("request.body.amount_cents", "exists", False),
]
EFFECTS = ["allow", "deny", "review"]
OPS = ("orders.refund",)


@st.composite
def rule_lists(draw, effects=EFFECTS, min_size=1, max_size=4):
    n = draw(st.integers(min_size, max_size))
    return [
        {"id": f"r{i}", "effect": draw(st.sampled_from(effects)),
         "conditions": draw(st.lists(st.sampled_from(CONDITIONS), max_size=3))}
        for i in range(n)
    ]


@st.composite
def policy_sets(draw, effects=EFFECTS, max_policies=4):
    n = draw(st.integers(0, max_policies))
    return [
        policy(draw(rule_lists(effects)), pid=f"p{i}", version=draw(st.integers(1, 5)), ops=OPS,
               enabled=draw(st.booleans()), agents=(AGENT,))
        for i in range(n)
    ]


@st.composite
def contexts(draw, **fixed):
    body = draw(st.one_of(st.none(), st.fixed_dictionaries(
        {}, optional={"amount_cents": st.sampled_from([0, 1, 4999, 5000, 5001, 10**6]),
                      "currency": st.sampled_from(["USD", "EUR", "GBP"]), "flag": st.booleans()})))
    return context(owner=draw(st.sampled_from(["user-1", "user-2", None])), body=body,
                   attrs=draw(st.one_of(st.just({}), st.just({"status": "delivered"}), st.just({"status": "x"}))), **fixed)


@SETTINGS
@given(policy_sets(), contexts(), st.sampled_from([BoundaryKind.ORGANIZATION, BoundaryKind.AGENT_SCOPE]),
       st.booleans())
def test_hard_boundaries_cannot_be_overridden_by_any_policy(policies, ctx_, failing, add_allow_all):
    boundaries = tuple(HardBoundary(b.kind, b.kind is not failing) for b in BOUNDS)
    extra = [policy([{"id": "all", "effect": "allow", "conditions": []}], pid="allow-all", ops=OPS)] if add_allow_all else []
    c = dataclasses.replace(ctx_, boundaries=boundaries)
    d = evaluate(policies + extra, c)
    assert d.kind is DecisionKind.DENY and d.reason_code == f"boundary_{failing.value}" and d.matched == ()


@SETTINGS
@given(policy_sets(), contexts(), st.integers(0, 4), st.sampled_from(["allow", "review"]))
def test_a_matching_unconditional_deny_cannot_be_overridden(policies, ctx_, position, other_effect):
    deny_policy = policy([{"id": "stop", "effect": "deny", "conditions": []}], pid="deny", ops=OPS)
    helpers = [policy([{"id": "x", "effect": other_effect, "conditions": []}], pid="helper", ops=OPS)]
    mixed = policies + helpers
    mixed.insert(min(position, len(mixed)), deny_policy)
    assert evaluate(mixed, ctx_).kind is DecisionKind.DENY


@SETTINGS
@given(policy_sets(effects=["deny", "review"]), contexts())
def test_without_an_allow_rule_nothing_is_ever_authorized(policies, ctx_):
    assert evaluate(policies, ctx_).kind is DecisionKind.DENY


@SETTINGS
@given(policy_sets(effects=["review"]), contexts())
def test_review_rules_alone_never_produce_review_or_allow(policies, ctx_):
    d = evaluate(policies, ctx_)
    assert d.kind is DecisionKind.DENY and d.review_requirements == ()


@SETTINGS
@given(policy_sets(), contexts(), st.data())
def test_decisions_do_not_depend_on_policy_or_rule_order(policies, ctx_, data):
    reference = evaluate(policies, ctx_)
    shuffled = data.draw(st.permutations(policies))
    assert evaluate(shuffled, ctx_) == reference  # complete equality, evidence included

    rule_shuffled = [
        dataclasses.replace(p, rules=tuple(data.draw(st.permutations(list(p.rules))))) for p in policies
    ]
    other = evaluate(rule_shuffled, ctx_)
    assert (other.kind, other.reason_code) == (reference.kind, reference.reason_code)
    assert sorted(map(repr, other.matched)) == sorted(map(repr, reference.matched))


@SETTINGS
@given(policy_sets(), contexts())
def test_decision_kinds_are_consistent_with_their_evidence(policies, ctx_):
    d = evaluate(policies, ctx_)
    effects = [m.effect for m in d.matched]
    if d.kind is DecisionKind.ALLOW:
        assert Effect.ALLOW in effects and Effect.DENY not in effects and Effect.REVIEW not in effects
    elif d.kind is DecisionKind.REVIEW:
        assert Effect.ALLOW in effects and Effect.DENY not in effects and d.review_requirements
    if Effect.DENY in effects:
        assert d.kind is DecisionKind.DENY


@SETTINGS
@given(policy_sets(), contexts())
def test_adding_an_allow_policy_never_turns_a_hard_denial_into_access(policies, ctx_):
    base = evaluate(policies, ctx_)
    more = policies + [policy([{"id": "all", "effect": "allow", "conditions": []}], pid="zz-allow", ops=OPS)]
    after = evaluate(more, ctx_)
    if base.kind is DecisionKind.DENY and base.reason_code in {"explicit_deny", "evaluation_error", "invalid_context"}:
        assert after.kind is DecisionKind.DENY
    assert after.kind is not DecisionKind.ALLOW or base.reason_code != "explicit_deny"


@SETTINGS
@given(contexts(), st.uuids())
def test_an_agent_type_restriction_never_selects_agents(ctx_, other_agent):
    p = policy([{"id": "all", "effect": "allow", "conditions": []}], agents=(str(other_agent),), ops=OPS,
               agent_type="independent")
    if str(other_agent) != AGENT:
        assert evaluate([p], ctx_).reason_code == "no_applicable_policy"
