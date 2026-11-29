import copy
import uuid

import pytest

from app.policies.definition import PolicyDefinitionError, canonical, parse_definition, parse_rules, parse_target
from app.policies.domain import Effect, Operator
from app.policies.endpoint_check import OperationInfo, check_against_operations

AGENT = str(uuid.uuid4())
TARGET = {"agent_ids": [AGENT], "operation_ids": ["orders.refund"]}


def cond(**over):
    base = {"field": "request.body.amount_cents", "op": "gt", "value": 5000}
    base.update(over)
    return base


def vf(ref, op="eq", field="request.body.amount_cents"):
    return {"field": field, "op": op, "value_from": ref}


def rules(*conditions, effect="allow", rid="r1"):
    return [{"id": rid, "effect": effect, "conditions": list(conditions)}]


def bad(raw, parser=parse_rules):
    with pytest.raises(PolicyDefinitionError) as info:
        parser(raw)
    return info.value


def test_valid_definition_round_trips_through_canonical_form():
    raw_rules = [
        {"id": "owned", "effect": "allow", "conditions": [
            {"field": "resource.owner_id", "op": "eq", "value_from": "principal.delegated_user_id"}]},
        {"id": "big", "effect": "review", "conditions": [cond(), {"field": "resource.attributes.status", "op": "in", "value": ["a", "b"]}]},
        {"id": "always", "effect": "deny", "conditions": []},
        {"id": "flag", "effect": "allow", "conditions": [{"field": "request.query.flag", "op": "exists", "value": False}]},
    ]
    raw_target = {"agent_ids": [AGENT], "operation_ids": ["b.read", "a.read"], "agent_type": "delegated"}
    target, parsed = parse_definition(raw_target, raw_rules)
    t, r = canonical(target, parsed)
    assert t["operation_ids"] == ["a.read", "b.read"]  # canonical order
    assert parse_definition(t, r) == (target, parsed)  # stable
    assert [x.effect for x in parsed] == [Effect.ALLOW, Effect.REVIEW, Effect.DENY, Effect.ALLOW]
    assert parsed[1].conditions[1].value == ("a", "b") and parsed[2].conditions == ()


@pytest.mark.parametrize(
    "target",
    [
        None, [], {}, {"agent_ids": [AGENT]}, {"operation_ids": ["a.b"]},
        {"agent_ids": [], "operation_ids": ["a.b"]},                          # no wildcard / empty list
        {"agent_ids": ["*"], "operation_ids": ["a.b"]}, {"agent_ids": [AGENT], "operation_ids": ["*"]},
        {"agent_ids": [AGENT], "operation_ids": []}, {"agent_ids": "all", "operation_ids": ["a.b"]},
        {"agent_ids": [AGENT, AGENT], "operation_ids": ["a.b"]},
        {"agent_ids": [AGENT.upper().replace("-", "")], "operation_ids": ["a.b"]},
        {"agent_ids": [AGENT], "operation_ids": ["a.b", "a.b"]},
        {"agent_ids": [AGENT], "operation_ids": ["Orders.Read"]},
        {"agent_ids": [AGENT], "operation_ids": ["a.b"], "agent_type": "robot"},
        {"agent_ids": [AGENT], "operation_ids": ["a.b"], "agent_type": None},
        {"agent_type": "delegated", "operation_ids": ["a.b"]},                 # a type alone selects nothing
        {"agent_ids": [AGENT], "operation_ids": ["a.b"], "extra": 1},
        {"agent_ids": [str(uuid.uuid4()) for _ in range(21)], "operation_ids": ["a.b"]},
        {"agent_ids": [AGENT], "operation_ids": [f"a.op{i}" for i in range(21)]},
    ],
)
def test_invalid_targets(target):
    bad(target, parse_target)


def test_agent_type_alone_never_selects_agents():
    err = bad({"agent_type": "delegated", "operation_ids": ["a.b"]}, parse_target)
    assert err.path == "target"


@pytest.mark.parametrize(
    "operator", ["EQ", "regex", "matches", "contains", "like", "between", "=", "==", "!=", "<", "starts_with", "", None, 5, ["eq"]]
)
def test_unsupported_operators(operator):
    assert bad(rules(cond(op=operator))).path.endswith(".op")


@pytest.mark.parametrize(
    "field",
    ["principal.credential_id", "principal.password", "request.headers.authorization", "request.body.a.b", "resource.attributes",
     "env.SECRET", "__import__('os')", "request.body.", "request.body.Amount", "resource.attributes.x.y", "", None, 5, ["a"]],
)
def test_unknown_or_forbidden_fields(field):
    assert bad(rules(cond(field=field))).path.endswith(".field")


@pytest.mark.parametrize(
    "condition",
    [
        cond(value=True), cond(value=5000.0), cond(value=None), cond(value="5000"), cond(value=[1]), cond(value={"a": 1}),
        cond(value=10**13), cond(value=-(10**13)),                                  # strict integers only
        cond(op="gte", value=False), cond(op="lt", value="9"),
        cond(op="in", value=5), cond(op="in", value=[]), cond(op="in", value=[1, "a"]), cond(op="in", value=[True]),
        cond(op="in", value=[1.5]), cond(op="in", value=list(range(51))), cond(op="not_in", value=[[1]]),
        cond(op="exists", value="yes"), cond(op="exists", value=1), cond(op="exists"), cond(op="exists", value=True, value_from="principal.agent_id"),
        cond(op="eq", value="x", value_from="principal.agent_id"), {"field": "request.body.amount_cents", "op": "eq"},
        vf("request.body.other"),                                                   # agent-controlled referent
        vf("not.a.field"), vf(5),
        cond(op="in", value=[1], value_from="principal.agent_id"),                  # value_from not for lists
        cond(field="principal.agent_id", op="gt", value=1),                         # ordering on a string field
        cond(field="principal.agent_id", op="eq", value=5),                         # type mismatch with a string field
        cond(field="principal.agent_id", op="in", value=[1, 2]),
        cond(value="x" * 129, op="eq"), cond(extra="x"), {"field": "request.body.x", "op": "eq", "value": 1, "regex": ".*"},
        "request.body.x == 5", ["request.body.x"], None, 5,
    ],
)
def test_invalid_conditions(condition):
    bad(rules(condition))


def test_value_from_must_be_trusted_and_not_for_ordering_on_strings():
    assert bad(rules(vf("request.path.order_id"))).path.endswith(".value_from")
    ok = rules({"field": "resource.owner_id", "op": "eq", "value_from": "principal.delegated_user_id"})
    assert parse_rules(ok)
    assert bad(rules({"field": "resource.attributes.n", "op": "gt", "value_from": "principal.agent_id"})).path.endswith(".value_from")


def test_exists_accepts_true_and_false_only():
    for v in (True, False):
        assert parse_rules(rules(cond(op="exists", value=v)))[0].conditions[0].value is v


@pytest.mark.parametrize(
    "raw",
    [
        None, {}, [], "rules",
        [{"id": "a", "effect": "allow"}], [{"id": "a", "conditions": []}], [{"effect": "allow", "conditions": []}],
        [{"id": "a", "effect": "grant", "conditions": []}], [{"id": "a", "effect": "ALLOW", "conditions": []}],
        [{"id": "a", "effect": None, "conditions": []}], [{"id": "A", "effect": "allow", "conditions": []}],
        [{"id": "", "effect": "allow", "conditions": []}], [{"id": "a" * 65, "effect": "allow", "conditions": []}],
        [{"id": "a", "effect": "allow", "conditions": [], "priority": 5}],
        [{"id": "a", "effect": "allow", "conditions": None}],
        [{"id": "a", "effect": "allow", "conditions": {"field": "x"}}],
        [{"id": "a", "effect": "allow", "conditions": "true"}],
        [{"id": "a", "effect": "allow", "conditions": []}, {"id": "a", "effect": "deny", "conditions": []}],  # duplicate id
        [{"id": f"r{i}", "effect": "allow", "conditions": []} for i in range(21)],
        [{"id": "a", "effect": "allow", "conditions": [{"field": "request.query.x", "op": "exists", "value": True}] * 11}],
        [{"id": "a", "effect": "allow", "conditions": [], "expr": "1 == 1"}],
        [{"id": "a", "effect": "allow", "conditions": [{"$expr": {"$eq": ["a", "b"]}}]}],
    ],
)
def test_invalid_rule_lists(raw):
    bad(raw)


def test_limits_at_the_boundary_are_accepted():
    assert len(parse_rules([{"id": f"r{i}", "effect": "allow", "conditions": []} for i in range(20)])) == 20
    assert parse_rules(rules(*[{"field": "request.query.x", "op": "exists", "value": True}] * 10))
    assert parse_rules(rules(cond(op="in", value=list(range(50)))))
    assert parse_rules(rules(cond(op="eq", value=10**12, field="request.body.n")))
    assert parse_rules(rules(cond(op="eq", value="x" * 128, field="resource.id")))


def test_definition_size_limit():
    big = [{"id": f"r{i}", "effect": "allow", "conditions": [
        {"field": f"request.query.q{j}", "op": "in", "value": [f"{'v' * 120}{k}" for k in range(50)]} for j in range(2)]}
        for i in range(20)]
    err = bad_def = None
    with pytest.raises(PolicyDefinitionError) as info:
        parse_definition(TARGET, big)
    assert info.value.path == "definition"


def test_error_details_never_echo_input():
    secret = "SUPER-SECRET-VALUE-123"
    for raw in (rules(cond(field=secret)), rules(cond(op=secret)), rules(cond(value=secret, field="request.body.x", op="gt")),
                [{"id": secret, "effect": "allow", "conditions": []}], rules(vf(secret))):
        err = bad(raw)
        assert secret not in err.detail and secret not in str(err)


def test_input_is_not_mutated():
    raw = rules(cond(op="in", value=[1, 2, 3]))
    before = copy.deepcopy(raw)
    parse_rules(raw)
    assert raw == before


# ---------------- endpoint metadata check ----------------
REFUND = OperationInfo("orders.refund", frozenset({"order_id"}), True, {"amount_cents": "integer", "currency": "string", "flag": "boolean"})
READ = OperationInfo("orders.read", frozenset({"order_id"}), True, None)
PRODUCTS = OperationInfo("products.read", frozenset(), False, None)


def check(rule_conditions, *ops):
    check_against_operations(parse_rules(rules(*rule_conditions)), ops)


def rejected(rule_conditions, *ops):
    with pytest.raises(PolicyDefinitionError):
        check(rule_conditions, *ops)


def test_metadata_accepts_matching_references():
    check([cond()], REFUND)
    check([cond(field="request.body.currency", op="eq", value="USD")], REFUND)
    check([cond(field="request.body.flag", op="eq", value=True)], REFUND)
    check([{"field": "request.path.order_id", "op": "eq", "value": "1"}], REFUND, READ)
    check([{"field": "resource.owner_id", "op": "eq", "value_from": "principal.delegated_user_id"}], REFUND, READ)
    check([{"field": "principal.agent_type", "op": "eq", "value": "delegated"}], PRODUCTS)  # no metadata needed
    check([cond(op="exists", value=True)], REFUND)


def test_metadata_rejects_mismatches():
    rejected([cond()], READ)                                              # no request schema, no body fields
    rejected([cond()], REFUND, READ)                                      # must be valid for every targeted operation
    rejected([cond(field="request.body.nope")], REFUND)
    rejected([cond(value="5000", op="eq")], REFUND)                       # string operand for an integer field
    rejected([cond(field="request.body.currency", op="gt", value=1)], REFUND)
    rejected([cond(field="request.body.flag", op="eq", value=1)], REFUND)
    rejected([cond(field="request.body.currency", op="in", value=[1, 2])], REFUND)
    rejected([{"field": "request.path.nope", "op": "eq", "value": "1"}], REFUND)
    rejected([{"field": "request.path.order_id", "op": "eq", "value": "1"}], PRODUCTS)
    rejected([{"field": "resource.owner_id", "op": "eq", "value": "u"}], PRODUCTS)  # no resource context
    rejected([{"field": "resource.attributes.status", "op": "exists", "value": True}], REFUND, PRODUCTS)
    rejected([{"field": "principal.agent_id", "op": "eq", "value_from": "resource.owner_id"}], PRODUCTS)
