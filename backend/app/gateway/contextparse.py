"""Validation of an upstream trusted-context response. Pure.

The response must describe exactly the requested resource. Owner and attributes come from here and
nowhere else; nothing from the agent's request can influence them."""

import re
from typing import Any

from app.policies.context import Resource

_NAME = re.compile(r"[a-z][a-z0-9_]{0,31}")
MAX_ATTRIBUTES = 20
MAX_STRING = 512
RESERVED = {"resource_type", "resource_id", "owner_id"}


class ContextInvalid(ValueError):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def parse_resource_context(payload: Any, *, expected_type: str, expected_id: str) -> Resource:
    if type(payload) is not dict:
        raise ContextInvalid("not an object")
    if payload.get("resource_type") != expected_type or type(payload.get("resource_type")) is not str:
        raise ContextInvalid("resource type mismatch")
    resource_id = payload.get("resource_id")
    if type(resource_id) is not str or resource_id != expected_id:
        raise ContextInvalid("resource identity mismatch")  # never accept a different resource's context
    owner = payload.get("owner_id")
    if owner is not None and (type(owner) is not str or not 0 < len(owner) <= MAX_STRING):
        raise ContextInvalid("owner")
    attributes: dict[str, str | int | bool] = {}
    for key, value in payload.items():
        if key in RESERVED or value is None:  # null means absent
            continue
        if type(key) is not str or not _NAME.fullmatch(key) or type(value) not in (str, int, bool):
            raise ContextInvalid("attribute")
        if type(value) is str and len(value) > MAX_STRING:
            raise ContextInvalid("attribute")
        attributes[key] = value
    if len(attributes) > MAX_ATTRIBUTES:
        raise ContextInvalid("attributes")
    return Resource(type=expected_type, id=expected_id, owner_id=owner, attributes=attributes)
