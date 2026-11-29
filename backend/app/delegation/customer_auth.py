"""Customer sessions: separate from administrator sessions (different cookie, prefix, table and CSRF)."""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from fastapi import Depends, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ApiError
from app.delegation.models import CustomerSession, ExternalUser
from app.identity.admin_deps import origin_allowed
from app.identity.tokens import (
    CUSTOMER_SESSION_TOKEN, constant_time_equals, customer_csrf_token_for, hash_token, new_customer_session_token,
)

SESSION_TTL = timedelta(minutes=15)
COOKIE_NAME = "warden_customer_session"
PRODUCTION_COOKIE_NAME = "__Host-warden_customer_session"
CSRF_HEADER = "x-csrf-token"


@dataclass(frozen=True)
class CustomerPrincipal:
    session_id: uuid.UUID
    organization_id: uuid.UUID
    external_user_id: uuid.UUID
    subject: str
    consent_session_id: uuid.UUID | None


def cookie_name(production: bool) -> str:
    return PRODUCTION_COOKIE_NAME if production else COOKIE_NAME


def cookie_attributes(production: bool) -> dict[str, object]:
    return {"httponly": True, "samesite": "strict", "secure": production, "path": "/", "max_age": int(SESSION_TTL.total_seconds())}


async def create_customer_session(
    session: AsyncSession, *, organization_id: uuid.UUID, external_user_id: uuid.UUID, consent_session_id: uuid.UUID | None,
    not_after: datetime | None,
) -> tuple[str, CustomerSession]:
    token = new_customer_session_token()
    now = datetime.now(UTC)
    expires = now + SESSION_TTL if not_after is None else min(now + SESSION_TTL, not_after)
    row = CustomerSession(organization_id=organization_id, external_user_id=external_user_id,
                          consent_session_id=consent_session_id, token_hash=hash_token(token), created_at=now, expires_at=expires)
    session.add(row)
    await session.flush()
    return token, row


async def lookup_customer(session: AsyncSession, token: str | None) -> CustomerPrincipal | None:
    if not token or not CUSTOMER_SESSION_TOKEN.fullmatch(token):
        return None
    row = (await session.execute(
        select(CustomerSession.id, CustomerSession.organization_id, CustomerSession.external_user_id,
               CustomerSession.consent_session_id, ExternalUser.subject)
        .join(ExternalUser, (ExternalUser.id == CustomerSession.external_user_id)
              & (ExternalUser.organization_id == CustomerSession.organization_id))
        .where(CustomerSession.token_hash == hash_token(token), CustomerSession.revoked_at.is_(None),
               CustomerSession.expires_at > func.now())
    )).first()
    if row is None:
        return None
    return CustomerPrincipal(row.id, row.organization_id, row.external_user_id, row.subject, row.consent_session_id)


async def current_customer(request: Request) -> CustomerPrincipal:
    token = request.cookies.get(cookie_name(request.app.state.settings.is_production))  # cookie only
    async with request.app.state.session_factory() as session:
        principal = await lookup_customer(session, token)
    if principal is None:
        raise ApiError("unauthorized")
    request.state.customer_session_token = token
    return principal


async def customer_mutation(request: Request, principal: CustomerPrincipal = Depends(current_customer)) -> CustomerPrincipal:
    if not origin_allowed(request):
        raise ApiError("csrf_failed")
    supplied = request.headers.get(CSRF_HEADER, "")
    if not supplied or not constant_time_equals(supplied, customer_csrf_token_for(request.state.customer_session_token)):
        raise ApiError("csrf_failed")
    return principal
