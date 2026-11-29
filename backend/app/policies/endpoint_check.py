"""Check a policy definition against registered endpoint metadata. Pure.

A policy's rules apply to every targeted operation, so each referenced field must be valid for all of them."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from app.policies.definition import PolicyDefinitionError
from app.policies.domain import ORDERING_OPERATORS, Condition, Rule
from app.policies.fields import field_spec

_SCHEMA_TYPES = {"integer": int, "string": str, "boolean": bool}


@dataclass(frozen=True)
class OperationInfo:
    operation_id: str
    path_params: frozenset[str]
    has_resource_context: bool
    body_types: Mapping[str, str] | None  # property name -> integer | string | boolean; None without a request schema


def _operand_types(condition: Condition) -> set[type]:
    value = condition.value
    if condition.value_from is not None or value is None:
        return set()  # decided at evaluation time
    if isinstance(value, tuple):
        return {type(v) for v in value}
    return {type(value)}


def _check_field(field: str, condition: Condition | None, op_info: OperationInfo, path: str) -> None:
    spec = field_spec(field)
    assert spec is not None  # the parser only produces catalogue fields
    if spec.group == "request_path" and spec.name not in op_info.path_params:
        raise PolicyDefinitionError(path, "path parameter does not exist on a targeted operation")
    if spec.group in ("resource", "resource_attribute") and not op_info.has_resource_context:
        raise PolicyDefinitionError(path, "a targeted operation has no resource context")
    if spec.group == "request_body":
        if op_info.body_types is None or spec.name not in op_info.body_types:
            raise PolicyDefinitionError(path, "body field is not declared by a targeted operation")
        declared = _SCHEMA_TYPES[op_info.body_types[spec.name]]
        if condition is not None:
            if condition.op in ORDERING_OPERATORS and declared is not int:
                raise PolicyDefinitionError(path, "body field is not an integer")
            types = _operand_types(condition)
            if types and types != {declared} and condition.op.value != "exists":
                raise PolicyDefinitionError(path, "operand type does not match the declared body type")


def check_against_operations(rules: Sequence[Rule], operations: Sequence[OperationInfo]) -> None:
    for op_info in operations:
        for i, rule in enumerate(rules):
            for j, condition in enumerate(rule.conditions):
                path = f"rules[{i}].conditions[{j}]"
                _check_field(condition.field, condition, op_info, f"{path}.field")
                if condition.value_from is not None:
                    _check_field(condition.value_from, None, op_info, f"{path}.value_from")
