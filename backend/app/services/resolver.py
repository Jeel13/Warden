"""Deterministic endpoint resolution. Pure: no HTTP, database or framework imports."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from app.services.paths import InvalidPath, match_segments, parse_template, validate_request_path

ALLOWED_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE"})


class ResolutionError(Exception):
    """Carries an internal reason code. Mapping to external responses is the gateway's job."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class EndpointDefinition:
    endpoint_id: UUID
    service_id: UUID
    operation_id: str
    method: str
    path_template: str
    enabled: bool
    risk_level: str
    resource_context: Mapping[str, Any] | None = None
    request_schema: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class ResolvedEndpoint:
    endpoint_id: UUID
    service_id: UUID
    operation_id: str
    method: str
    path_template: str
    path_params: Mapping[str, str]
    resource_context: Mapping[str, Any] | None
    request_schema: Mapping[str, Any] | None
    risk_level: str


def resolve(endpoints: Sequence[EndpointDefinition], method: str, path: str) -> ResolvedEndpoint:
    """Resolve a method and raw path to one registered endpoint, or raise ResolutionError."""
    if method not in ALLOWED_METHODS:
        raise ResolutionError("invalid_method")
    try:
        segments = validate_request_path(path)
    except InvalidPath:
        raise ResolutionError("invalid_path") from None

    path_matches: list[tuple[EndpointDefinition, dict[str, str]]] = []
    for endpoint in endpoints:
        params = match_segments(parse_template(endpoint.path_template), segments)
        if params is not None:
            path_matches.append((endpoint, params))

    if not path_matches:
        raise ResolutionError("operation_not_found")
    same_method = [(e, p) for e, p in path_matches if e.method == method]
    if not same_method:
        raise ResolutionError("method_not_allowed")
    if len(same_method) > 1:
        raise ResolutionError("ambiguous_route")
    endpoint, params = same_method[0]
    if not endpoint.enabled:
        raise ResolutionError("endpoint_disabled")
    return ResolvedEndpoint(
        endpoint_id=endpoint.endpoint_id,
        service_id=endpoint.service_id,
        operation_id=endpoint.operation_id,
        method=endpoint.method,
        path_template=endpoint.path_template,
        path_params=params,
        resource_context=endpoint.resource_context,
        request_schema=endpoint.request_schema,
        risk_level=endpoint.risk_level,
    )
