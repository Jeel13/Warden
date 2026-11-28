"""Administrator sessions, cookies and CSRF. Sessions are server-side and checked on every request."""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.identity.models import Administrator, AdminSession
from app.identity.tokens import SESSION_TOKEN, hash_token, new_session_token

SESSION_TTL = timedelta(hours=8)
COOKIE_NAME = "warden_session"
PRODUCTION_COOKIE_NAME = "__Host-warden_session"  # requires Secure, Path=/ and no Domain


@dataclass(frozen=True)
class AdminPrincipal:
    administrator_id: uuid.UUID
    organization_id: uuid.UUID
    session_id: uuid.UUID
    username: str


def cookie_name(production: bool) -> str:
    return PRODUCTION_COOKIE_NAME if production else COOKIE_NAME


def cookie_attributes(production: bool) -> dict[str, object]:
    return {
        "httponly": True,
        "samesite": "strict",
        "secure": production,
        "path": "/",
        "max_age": int(SESSION_TTL.total_seconds()),
    }


async def create_session(session: AsyncSession, admin: Administrator) -> tuple[str, AdminSession]:
    """Returns (plaintext token, row). Only the token's SHA-256 hash is stored."""
    token = new_session_token()
    now = datetime.now(UTC)
    row = AdminSession(
        organization_id=admin.organization_id, administrator_id=admin.id,
        token_hash=hash_token(token), created_at=now, expires_at=now + SESSION_TTL,
    )
    session.add(row)
    await session.flush()
    return token, row


async def lookup_session(session: AsyncSession, token: str | None) -> AdminPrincipal | None:
    """Current, unrevoked, unexpired session of an enabled administrator, or None. No caching."""
    if not token or not SESSION_TOKEN.fullmatch(token):
        return None
    row = (await session.execute(
        select(AdminSession.id, AdminSession.administrator_id, AdminSession.organization_id, Administrator.username)
        .join(Administrator, (Administrator.id == AdminSession.administrator_id)
              & (Administrator.organization_id == AdminSession.organization_id))
        .where(
            AdminSession.token_hash == hash_token(token),
            AdminSession.revoked_at.is_(None),
            AdminSession.expires_at > func.now(),
            Administrator.enabled.is_(True),
        )
    )).first()
    if row is None:
        return None
    return AdminPrincipal(
        administrator_id=row.administrator_id, organization_id=row.organization_id,
        session_id=row.id, username=row.username,
    )


async def revoke_session(session: AsyncSession, session_id: uuid.UUID) -> None:
    await session.execute(
        update(AdminSession).where(AdminSession.id == session_id, AdminSession.revoked_at.is_(None))
        .values(revoked_at=func.now())
    )


async def revoke_all_sessions(session: AsyncSession, administrator_id: uuid.UUID) -> int:
    result = await session.execute(
        update(AdminSession)
        .where(AdminSession.administrator_id == administrator_id, AdminSession.revoked_at.is_(None))
        .values(revoked_at=func.now())
    )
    return result.rowcount or 0
