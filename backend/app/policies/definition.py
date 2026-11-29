"""Policy definition parsing and validation. Pure.

Hand-written and strict: unknown keys are rejected at every level, types are compared exactly
(`True` is not an integer), and errors carry a structural path with a fixed reason, never the
offending value. Used both when policies are written and when stored policies are loaded."""

import json
import re
import uuid
from typing import Any

from app.policies.domain import (
    COMPARISON_OPERATORS, LIST_OPERATORS, ORDERING_OPERATORS, Condition, Effect, Operator, PolicyTarget, Rule,
)
from app.policies.fields import field_spec

MAX_AGENT_IDS = 20
MAX_OPERATION_IDS = 20
MAX_RULES = 20
MAX_CONDITIONS = 10
MAX_LIST_ITEMS = 50
MAX_STRING = 128
MAX_INT = 10**12
MAX_DEFINITION_BYTES = 16 * 1024

_RULE_ID = re.compile(r"[a-z][a-z0-9_-]{0,63}")
_OPERATION_ID = re.compile(r"[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+")
AGENT_TYPES = ("independent", "delegated")


class PolicyDefinitionError(ValueError):
    """`path` locates the problem structurally, `reason` is a fixed phrase. Neither echoes input."""

    def __init__(self, path: str, reason: str) -> None:
        super().__init__(f"{path}: {reason}")
        self.path = path
        self.reason = reason

    @property
    def detail(self) -> str:
        return f"{self.path}: {self.reason}"


def _fail(path: str, reason: str) -> PolicyDefinitionError:
    return PolicyDefinitionError(path, reason)


def _object(value: Any, path: str, allowed: set[str], required: set[str]) -> dict[str, Any]:
    if type(value) is not dict:
        raise _fail(path, "must be an object")
    unknown = set(value) - allowed
    if unknown or any(type(k) is not str for k in value):
        raise _fail(path, "contains an unsupported key")
    missing = required - set(value)
    if missing:
        raise _fail(path, "is missing a required key")
    return value


def _id_list(value: Any, path: str, limit: int, check) -> tuple[str, ...]:
    if type(value) is not list or not 1 <= len(value) <= limit:
        raise _fail(path, f"must be a list of 1 to {limit} items")
    out = []
    for i, item in enumerate(value):
        if type(item) is not str:
            raise _fail(f"{path}[{i}]", "must be a string")
        out.append(check(item, f"{path}[{i}]"))
    if len(set(out)) != len(out):
        raise _fail(path, "contains duplicates")
    return tuple(out)


def _agent_id(item: str, path: str) -> str:
    try:
        parsed = uuid.UUID(item)
    except ValueError:
        raise _fail(path, "must be a UUID") from None
    if str(parsed) != item.lower():
        raise _fail(path, "must be a canonical UUID")
    return str(parsed)


def _operation_id(item: str, path: str) -> str:
    if not _OPERATION_ID.fullmatch(item) or len(item) > 100:
        raise _fail(path, "must be an operation ID")
    return item


def parse_target(raw: Any) -> PolicyTarget:
    data = _object(raw, "target", {"agent_ids", "operation_ids", "agent_type"}, {"agent_ids", "operation_ids"})
    agent_type = data.get("agent_type")
    if "agent_type" in data and (type(agent_type) is not str or agent_type not in AGENT_TYPES):
        raise _fail("target.agent_type", "must be independent or delegated")
    return PolicyTarget(
        agent_ids=frozenset(_id_list(data["agent_ids"], "target.agent_ids", MAX_AGENT_IDS, _agent_id)),
        operation_ids=frozenset(_id_list(data["operation_ids"], "target.operation_ids", MAX_OPERATION_IDS, _operation_id)),
        agent_type=agent_type,
    )


def _scalar(value: Any, path: str, *, allow_bool: bool) -> str | int | bool:
    t = type(value)  # exact type: bool is not int, floats and None are rejected
    if t is str:
        if len(value) > MAX_STRING:
            raise _fail(path, "string too long")
        return value
    if t is int:
        if abs(value) > MAX_INT:
            raise _fail(path, "integer out of range")
        return value
    if t is bool and allow_bool:
        return value
    raise _fail(path, "unsupported value type")


def _parse_condition(raw: Any, path: str) -> Condition:
    data = _object(raw, path, {"field", "op", "value", "value_from"}, {"field", "op"})
    spec = field_spec(data["field"])
    if spec is None:
        raise _fail(f"{path}.field", "is not a supported context field")
    op_raw = data["op"]
    try:
        if type(op_raw) is not str:
            raise ValueError
        op = Operator(op_raw)
    except ValueError:
        raise _fail(f"{path}.op", "is not a supported operator") from None
    has_value, has_from = "value" in data, "value_from" in data

    if op is Operator.EXISTS:
        if not has_value or has_from or type(data["value"]) is not bool:
            raise _fail(path, "exists requires a boolean value and no value_from")
        return Condition(spec.path, op, data["value"])

    if op in LIST_OPERATORS:
        if not has_value or has_from:
            raise _fail(path, f"{op.value} requires a list value")
        items = data["value"]
        if type(items) is not list or not 1 <= len(items) <= MAX_LIST_ITEMS:
            raise _fail(f"{path}.value", f"must be a list of 1 to {MAX_LIST_ITEMS} items")
        parsed = tuple(_scalar(v, f"{path}.value[{i}]", allow_bool=False) for i, v in enumerate(items))
        if len({type(v) for v in parsed}) != 1:
            raise _fail(f"{path}.value", "must contain items of one type")
        if spec.value_type is str and type(parsed[0]) is not str:
            raise _fail(f"{path}.value", "type does not match the field")
        return Condition(spec.path, op, parsed)

    assert op in COMPARISON_OPERATORS
    if has_value == has_from:
        raise _fail(path, "requires exactly one of value or value_from")
    if op in ORDERING_OPERATORS and spec.value_type is not None:
        raise _fail(f"{path}.field", "is not numeric")
    if has_from:
        ref = field_spec(data["value_from"])
        if ref is None or not ref.trusted:
            raise _fail(f"{path}.value_from", "must be a trusted context field")
        if op in ORDERING_OPERATORS and ref.value_type is not None:
            raise _fail(f"{path}.value_from", "is not numeric")
        return Condition(spec.path, op, None, ref.path)
    value = _scalar(data["value"], f"{path}.value", allow_bool=op in (Operator.EQ, Operator.NEQ))
    if op in ORDERING_OPERATORS and type(value) is not int:
        raise _fail(f"{path}.value", "must be an integer")
    if spec.value_type is str and type(value) is not str:
        raise _fail(f"{path}.value", "type does not match the field")
    return Condition(spec.path, op, value)


def parse_rules(raw: Any) -> tuple[Rule, ...]:
    if type(raw) is not list or not 1 <= len(raw) <= MAX_RULES:
        raise _fail("rules", f"must be a list of 1 to {MAX_RULES} rules")
    rules, seen = [], set()
    for i, item in enumerate(raw):
        path = f"rules[{i}]"
        data = _object(item, path, {"id", "effect", "conditions"}, {"id", "effect", "conditions"})
        rule_id = data["id"]
        if type(rule_id) is not str or not _RULE_ID.fullmatch(rule_id):
            raise _fail(f"{path}.id", "is not a valid rule ID")
        if rule_id in seen:
            raise _fail(f"{path}.id", "is a duplicate rule ID")
        seen.add(rule_id)
        try:
            effect = Effect(data["effect"]) if type(data["effect"]) is str else None
        except ValueError:
            effect = None
        if effect is None:
            raise _fail(f"{path}.effect", "must be allow, deny or review")
        conditions = data["conditions"]
        if type(conditions) is not list or len(conditions) > MAX_CONDITIONS:
            raise _fail(f"{path}.conditions", f"must be a list of at most {MAX_CONDITIONS} conditions")
        rules.append(Rule(rule_id, effect, tuple(_parse_condition(c, f"{path}.conditions[{j}]") for j, c in enumerate(conditions))))
    return tuple(rules)


def canonical(target: PolicyTarget, rules: tuple[Rule, ...]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Deterministic JSON-serializable form (sorted target lists, rule and condition order preserved)."""
    t: dict[str, Any] = {"agent_ids": sorted(target.agent_ids), "operation_ids": sorted(target.operation_ids)}
    if target.agent_type is not None:
        t["agent_type"] = target.agent_type
    out_rules = []
    for rule in rules:
        conditions = []
        for c in rule.conditions:
            item: dict[str, Any] = {"field": c.field, "op": c.op.value}
            if c.value_from is not None:
                item["value_from"] = c.value_from
            else:
                item["value"] = list(c.value) if isinstance(c.value, tuple) else c.value
            conditions.append(item)
        out_rules.append({"id": rule.id, "effect": rule.effect.value, "conditions": conditions})
    return t, out_rules


def parse_definition(target_raw: Any, rules_raw: Any) -> tuple[PolicyTarget, tuple[Rule, ...]]:
    target, rules = parse_target(target_raw), parse_rules(rules_raw)
    t, r = canonical(target, rules)
    if len(json.dumps({"target": t, "rules": r}, separators=(",", ":"))) > MAX_DEFINITION_BYTES:
        raise _fail("definition", "is too large")
    return target, rules
