"""Stable reason codes and the standard error envelope for Warden-generated errors."""

from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

# Messages are fixed strings. They never echo request input or exception text.
MESSAGES = {
    "not_found": "Resource not found.",
    "method_not_allowed": "Method not allowed.",
    "validation_error": "Request validation failed.",
    "dependency_unavailable": "A required dependency is unavailable.",
    "internal_error": "Internal server error.",
    "http_error": "Request failed.",
    "unauthorized": "Authentication required.",
    "invalid_credentials": "Invalid credentials.",
    "invalid_credential": "Invalid credential.",
    "csrf_failed": "Request rejected.",
    "rate_limited": "Too many attempts. Try again later.",
    "conflict_slug": "A service with this slug already exists.",
    "conflict_operation_id": "This operation ID already exists.",
    "conflict_route": "This route already exists.",
    "conflict_name": "This name is already in use.",
    "invalid_transition": "This state change is not allowed.",
    "agent_not_active": "The agent is not active.",
    "ambiguous_route": "The route overlaps an existing route.",
    "invalid_destination": "The upstream destination is not allowed.",
    "invalid_auth_config": "The authentication configuration is not allowed.",
    "invalid_policy": "The policy definition is not valid.",
    "invalid_reference": "A referenced service, agent or operation does not exist.",
    "version_conflict": "The policy was changed by someone else. Reload and try again.",
    "invalid_path": "The request path is not valid.",
    "invalid_query": "Query parameters are not supported.",
    "invalid_request": "The request headers or body are not valid.",
    "unsupported_media_type": "The content type is not supported.",
    "payload_too_large": "The request body is too large.",
    "access_denied": "Access denied.",
    "approval_required": "Human approval is required for this request.",
    "upstream_unavailable": "The upstream service is unavailable.",
    "upstream_timeout": "The upstream service did not respond in time.",
    "upstream_invalid_response": "The upstream response was not valid.",
    "outcome_unrecorded": "The outcome of the request could not be recorded.",
    "invalid_grant": "The authorization code or request is not valid.",
    "entitlement_insufficient": "The customer is not entitled to the requested scope.",
    "scope_exceeded": "The requested scope exceeds the available authority.",
    "invalid_scope": "The requested scope is not valid.",
    "idempotency_key_required": "An Idempotency-Key header is required for this operation.",
    "duplicate_request": "This request was already submitted with the same idempotency key.",
    "idempotency_key_conflict": "The idempotency key was already used for a different request.",
    "approval_invalidated": "The approval is no longer valid for execution.",
    "demo_busy": "Another demonstration session is in progress. Please try again later.",
    "demo_session_ended": "This demonstration session has ended.",
    "demo_unavailable": "The demonstration is not available right now.",
    "invalid_access_code": "The access code is not valid.",
    "demo_capacity_reached": "The demonstration has reached its session limit for now. Please try again later.",
    "demo_step_out_of_order": "This step is not available yet. Complete the previous steps first.",
    "demo_step_in_progress": "Another step of this session is still running. Please wait.",
}
STATUS_CODES = {404: "not_found", 405: "method_not_allowed"}
# Reason code to HTTP status for ApiError and registry errors.
CODE_STATUS = {
    "unauthorized": 401, "invalid_credentials": 401, "invalid_credential": 401,
    "csrf_failed": 403, "not_found": 404, "rate_limited": 429, "validation_error": 422,
    "conflict_slug": 409, "conflict_operation_id": 409, "conflict_route": 409, "conflict_name": 409,
    "invalid_transition": 409, "agent_not_active": 409,
    "ambiguous_route": 422, "invalid_destination": 422, "invalid_auth_config": 422,
    "invalid_policy": 422, "invalid_reference": 422, "version_conflict": 409,
    "invalid_path": 400, "invalid_query": 422, "invalid_request": 422, "unsupported_media_type": 415,
    "payload_too_large": 413, "access_denied": 403, "approval_required": 403, "upstream_unavailable": 502,
    "upstream_timeout": 504, "upstream_invalid_response": 502, "outcome_unrecorded": 500,
    "dependency_unavailable": 503, "method_not_allowed": 405,
    "invalid_grant": 400, "entitlement_insufficient": 409, "scope_exceeded": 422, "invalid_scope": 422,
    "idempotency_key_required": 422, "duplicate_request": 409, "idempotency_key_conflict": 409,
    "approval_invalidated": 409,
    "demo_busy": 409, "demo_session_ended": 401, "demo_unavailable": 503, "invalid_access_code": 401,
    "demo_capacity_reached": 429, "demo_step_out_of_order": 409, "demo_step_in_progress": 409,
}


class ApiError(Exception):
    """A deliberate, client-visible failure with a stable reason code. Messages are fixed strings."""

    def __init__(
        self, code: str, headers: dict[str, str] | None = None, detail: str | None = None,
        extra: dict[str, str | None] | None = None,
    ) -> None:
        super().__init__(code)
        self.code = code
        self.status = CODE_STATUS[code]
        self.headers = headers
        self.extra = extra  # trusted fixed fields such as reason_code or execution_status
        self.detail = detail  # a safe, structural location such as "rules[0].conditions[1].op". Never user input.

UNKNOWN_REQUEST_ID = "unknown"


def error_body(
    code: str, request_id: str, detail: str | None = None, extra: dict[str, str | None] | None = None
) -> dict[str, Any]:
    body: dict[str, Any] = {"code": code, "message": MESSAGES[code], "request_id": request_id}
    if detail is not None:
        body["detail"] = detail
    if extra:
        body.update(extra)
    return {"error": body}


def error_response(
    request_id: str, status_code: int, code: str, headers: dict[str, str] | None = None, detail: str | None = None,
    extra: dict[str, str | None] | None = None,
) -> JSONResponse:
    return JSONResponse(error_body(code, request_id, detail, extra), status_code=status_code, headers=headers)


def _request_id(request: Request) -> str:
    return getattr(request.state, "request_id", UNKNOWN_REQUEST_ID)


async def _http_exception_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    code = STATUS_CODES.get(exc.status_code, "http_error")
    return error_response(_request_id(request), exc.status_code, code, headers=exc.headers)


async def _validation_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    return error_response(_request_id(request), 422, "validation_error")


async def _api_error_handler(request: Request, exc: ApiError) -> JSONResponse:
    return error_response(_request_id(request), exc.status, exc.code, headers=exc.headers, detail=exc.detail, extra=exc.extra)


def install_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(ApiError, _api_error_handler)  # type: ignore[arg-type]
    app.add_exception_handler(StarletteHTTPException, _http_exception_handler)  # type: ignore[arg-type]
    app.add_exception_handler(RequestValidationError, _validation_handler)  # type: ignore[arg-type]
