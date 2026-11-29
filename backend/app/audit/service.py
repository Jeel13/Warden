"""Append-only audit writer. There is deliberately no update or delete method.

The table is writable by the application's database role like any other, so this is append-only
through the application interface only. It is not tamper-proof."""

import json
import uuid
from collections.abc import Mapping
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.models import AuditEvent

FORBIDDEN_KEY_PARTS = ("password", "secret", "token", "hash", "authorization", "cookie")
MAX_METADATA_KEYS = 20
MAX_STRING_LENGTH = 200
MAX_DETAILS_BYTES = 16 * 1024
MAX_DETAILS_DEPTH = 8


@dataclass(frozen=True)
class AuditContext:
    actor_type: str  # admin | agent | system | anonymous | customer
    actor_id: uuid.UUID | None = None
    request_id: uuid.UUID | None = None


def parse_request_id(value: str | None) -> uuid.UUID | None:
    try:
        return uuid.UUID(value) if value else None
    except ValueError:
        return None


def validate_metadata(metadata: Mapping[str, object] | None) -> dict[str, object]:
    """Metadata must be a small, flat mapping of scalars with no secret-looking keys."""
    if metadata is None:
        return {}
    if len(metadata) > MAX_METADATA_KEYS:
        raise ValueError("too many metadata keys")
    clean: dict[str, object] = {}
    for key, value in metadata.items():
        if not isinstance(key, str) or not key or len(key) > 64:
            raise ValueError("invalid metadata key")
        if any(part in key.lower() for part in FORBIDDEN_KEY_PARTS):
            raise ValueError("metadata key looks like a secret")
        if isinstance(value, str):
            if len(value) > MAX_STRING_LENGTH:
                raise ValueError("metadata value too long")
        elif not (value is None or isinstance(value, (bool, int))):
            raise ValueError("metadata values must be flat scalars")
        clean[key] = value
    return clean


def _check_details(value: object, depth: int = 1) -> None:
    if depth > MAX_DETAILS_DEPTH:
        raise ValueError("details nested too deeply")
    if isinstance(value, Mapping):
        for key, item in value.items():
            if not isinstance(key, str) or any(part in key.lower() for part in FORBIDDEN_KEY_PARTS):
                raise ValueError("details key looks like a secret")
            _check_details(item, depth + 1)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _check_details(item, depth + 1)
    elif not (value is None or isinstance(value, (str, int, bool))):
        raise ValueError("details values must be JSON scalars")


def validate_details(details: Mapping[str, object] | None) -> dict[str, object] | None:
    """Structured, reconstructable change data (for example a policy definition). Bounded and secret-free."""
    if details is None:
        return None
    _check_details(details)
    if len(json.dumps(details, separators=(",", ":"))) > MAX_DETAILS_BYTES:
        raise ValueError("details too large")
    return json.loads(json.dumps(details))


class AuditService:
    async def record(
        self,
        session: AsyncSession,
        ctx: AuditContext,
        *,
        organization_id: uuid.UUID | None,
        event_type: str,
        target_type: str | None = None,
        target_id: uuid.UUID | None = None,
        metadata: Mapping[str, object] | None = None,
        details: Mapping[str, object] | None = None,
    ) -> AuditEvent:
        event = AuditEvent(
            organization_id=organization_id, actor_type=ctx.actor_type, actor_id=ctx.actor_id,
            event_type=event_type, target_type=target_type, target_id=target_id, request_id=ctx.request_id,
            event_metadata=validate_metadata(metadata), details=validate_details(details),
        )
        session.add(event)
        await session.flush()
        return event


audit = AuditService()
