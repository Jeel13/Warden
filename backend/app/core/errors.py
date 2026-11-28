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
}
STATUS_CODES = {404: "not_found", 405: "method_not_allowed"}

UNKNOWN_REQUEST_ID = "unknown"


def error_body(code: str, request_id: str) -> dict[str, Any]:
    return {"error": {"code": code, "message": MESSAGES[code], "request_id": request_id}}


def error_response(
    request_id: str, status_code: int, code: str, headers: dict[str, str] | None = None
) -> JSONResponse:
    return JSONResponse(error_body(code, request_id), status_code=status_code, headers=headers)


def _request_id(request: Request) -> str:
    return getattr(request.state, "request_id", UNKNOWN_REQUEST_ID)


async def _http_exception_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    code = STATUS_CODES.get(exc.status_code, "http_error")
    return error_response(_request_id(request), exc.status_code, code, headers=exc.headers)


async def _validation_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    return error_response(_request_id(request), 422, "validation_error")


def install_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(StarletteHTTPException, _http_exception_handler)  # type: ignore[arg-type]
    app.add_exception_handler(RequestValidationError, _validation_handler)  # type: ignore[arg-type]
