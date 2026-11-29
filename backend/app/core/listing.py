"""Shared validation for administrator read APIs: bounded time ranges and read-side redaction."""
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any
from app.audit.service import FORBIDDEN_KEY_PARTS
from app.core.errors import ApiError

MAX_SPAN = timedelta(days=90)
REDACTED = "[redacted]"


def time_range(since: datetime | None, until: datetime | None) -> tuple[datetime | None, datetime | None]:
    """Timezone-aware ISO 8601 only, since < until, at most 90 days apart."""
    for value in (since, until):
        if value is not None and value.tzinfo is None:
            raise ApiError("validation_error")
    if since is not None and until is not None and (since >= until or until - since > MAX_SPAN):
        raise ApiError("validation_error")
    return since, until


def redact(value: Any, depth: int = 0) -> Any:
    """Defense in depth on read: audit data is sanitized at write time, but never echo secret-looking keys."""
    if depth > 10:
        return REDACTED
    if isinstance(value, Mapping):
        return {k: (REDACTED if isinstance(k, str) and any(p in k.lower() for p in FORBIDDEN_KEY_PARTS) else redact(v, depth + 1))
                for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v, depth + 1) for v in value]
    return value
