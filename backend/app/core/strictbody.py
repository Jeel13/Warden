"""Strict JSON request bodies for security-sensitive routes (duplicate keys, non-finite numbers, size, depth)."""

from typing import TypeVar

from fastapi import Request
from pydantic import BaseModel, ValidationError

from app.core.errors import ApiError
from app.policies.strictjson import MAX_BYTES, StrictJsonError, loads_strict

M = TypeVar("M", bound=BaseModel)


async def read_model(request: Request, model: type[M], *, max_bytes: int = MAX_BYTES) -> M:
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        raise ApiError("validation_error")
    declared = request.headers.get("content-length")
    if declared is not None and (not declared.isdigit() or int(declared) > max_bytes):
        raise ApiError("validation_error")
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > max_bytes:
            raise ApiError("validation_error")
        chunks.append(chunk)
    try:
        return model.model_validate(loads_strict(b"".join(chunks)))
    except (StrictJsonError, ValidationError):
        raise ApiError("validation_error") from None
