"""Structured JSON logging. Only whitelisted fields are emitted."""

import json
import logging
import sys
from datetime import UTC, datetime

# Fields that may be attached to log records via `extra=`. Anything else is dropped,
# so bodies, headers and query strings cannot leak by accident.
ALLOWED_FIELDS = ("request_id", "method", "path", "status", "duration_ms", "error_type", "event", "reason")


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for field in ALLOWED_FIELDS:
            if hasattr(record, field):
                payload[field] = getattr(record, field)
        return json.dumps(payload, separators=(",", ":"))


def configure_logging(level: str) -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
