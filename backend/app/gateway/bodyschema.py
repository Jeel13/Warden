"""Enforcement of the registry's restricted request-schema subset. Pure.

This is the same subset the registry stores (`type: object`, `additionalProperties: false`, `required`,
properties of type integer, string or boolean with minimum, maximum, maxLength, enum). It is not a second
schema language: anything outside the subset fails closed."""

from collections.abc import Mapping
from typing import Any

MAX_INTEGER = 10**12
_SCHEMA_KEYS = {"type", "additionalProperties", "required", "properties"}
_PROPERTY_KEYS = {
    "integer": {"type", "minimum", "maximum"},
    "string": {"type", "maxLength", "enum"},
    "boolean": {"type"},
}


class BodyInvalid(ValueError):
    """`path` names the offending property (a registered name, never input text)."""

    def __init__(self, path: str) -> None:
        super().__init__(path)
        self.path = path


def validate_body(schema: Mapping[str, Any], data: Any) -> dict[str, Any]:
    if set(schema) - _SCHEMA_KEYS or schema.get("type") != "object" or schema.get("additionalProperties") is not False:
        raise BodyInvalid("schema")
    properties = schema.get("properties", {})
    required = schema.get("required", [])
    if type(data) is not dict:
        raise BodyInvalid("body")
    if any(key not in properties for key in data):
        raise BodyInvalid("unknown_field")
    for name in required:
        if name not in data:
            raise BodyInvalid(name)
    for name, value in data.items():
        spec = properties[name]
        kind = spec.get("type")
        if kind not in _PROPERTY_KEYS or set(spec) - _PROPERTY_KEYS[kind]:
            raise BodyInvalid("schema")
        if kind == "integer":
            if type(value) is not int or abs(value) > MAX_INTEGER:  # bool, float and strings are not integers
                raise BodyInvalid(name)
            if "minimum" in spec and value < spec["minimum"]:
                raise BodyInvalid(name)
            if "maximum" in spec and value > spec["maximum"]:
                raise BodyInvalid(name)
        elif kind == "string":
            if type(value) is not str:
                raise BodyInvalid(name)
            if "maxLength" in spec and len(value) > spec["maxLength"]:
                raise BodyInvalid(name)
            if "enum" in spec and value not in spec["enum"]:
                raise BodyInvalid(name)
        elif type(value) is not bool:
            raise BodyInvalid(name)
    return dict(data)
