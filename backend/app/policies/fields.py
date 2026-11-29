"""Field catalogue: the only context fields a policy may reference. Pure."""

import re
from dataclasses import dataclass
from typing import Any

NAME = re.compile(r"[a-z][a-z0-9_]{0,31}")


class _Missing:
    def __repr__(self) -> str:  # pragma: no cover
        return "MISSING"


MISSING = _Missing()


@dataclass(frozen=True)
class FieldSpec:
    path: str
    trusted: bool
    value_type: type | None  # str for statically typed string fields, None for dynamic scalars
    group: str  # principal | action | resource | resource_attribute | request_path | request_query | request_body
    name: str | None = None  # the trailing name for dynamic groups


_STATIC = {
    "principal.agent_id": FieldSpec("principal.agent_id", True, str, "principal"),
    "principal.agent_type": FieldSpec("principal.agent_type", True, str, "principal"),
    "principal.organization_id": FieldSpec("principal.organization_id", True, str, "principal"),
    "principal.delegated_user_id": FieldSpec("principal.delegated_user_id", True, str, "principal"),
    "action.operation_id": FieldSpec("action.operation_id", True, str, "action"),
    "action.method": FieldSpec("action.method", True, str, "action"),
    "resource.type": FieldSpec("resource.type", True, str, "resource"),
    "resource.id": FieldSpec("resource.id", True, str, "resource"),
    "resource.owner_id": FieldSpec("resource.owner_id", True, str, "resource"),
}

_DYNAMIC = {
    "resource.attributes": ("resource_attribute", True, None),
    "request.path": ("request_path", False, str),
    "request.query": ("request_query", False, None),
    "request.body": ("request_body", False, None),
}


def field_spec(path: Any) -> FieldSpec | None:
    """Return the spec for a supported field reference, or None. Nothing deeper than the catalogue."""
    if not isinstance(path, str):
        return None
    if path in _STATIC:
        return _STATIC[path]
    prefix, _, name = path.rpartition(".")
    if prefix in _DYNAMIC and NAME.fullmatch(name):
        group, trusted, value_type = _DYNAMIC[prefix]
        return FieldSpec(path, trusted, value_type, group, name)
    return None


def lookup(context: Any, spec: FieldSpec) -> Any:
    """Return the value of a field in an AuthorizationContext, or MISSING."""
    group, name = spec.group, spec.name
    if group == "principal":
        value = getattr(context.principal, spec.path.split(".", 1)[1])
    elif group == "action":
        value = getattr(context.action, spec.path.split(".", 1)[1])
    elif group in ("resource", "resource_attribute"):
        resource = context.resource
        if resource is None:
            return MISSING
        value = resource.attributes.get(name, MISSING) if group == "resource_attribute" else {
            "resource.type": resource.type, "resource.id": resource.id, "resource.owner_id": resource.owner_id,
        }[spec.path]
    elif group == "request_path":
        value = context.request.path.get(name, MISSING)
    elif group == "request_query":
        value = context.request.query.get(name, MISSING)
    else:  # request_body
        body = context.request.body
        value = MISSING if body is None else body.get(name, MISSING)
    return MISSING if value is None else value
