"""Consent identity binding for the hosted judge demonstration (Specification 10).

A consent request started with a demonstration session's own bootstrap credential may be signed in to, decided and
redeemed only by that session's fictional customer (`<prefix>_c1`). Any other customer account, including the
seeded customers and other sessions' fictional customers, is refused before a customer session, a decision, an
authorization code or a delegated credential exists. Consent requests not started by a demonstration session are
unaffected, and nothing here runs unless the demonstration is enabled.
"""
import uuid
from fastapi import Request
from sqlalchemy import select
from app.delegation.models import ConsentSession, ExternalUser
from app.demo.models import DemoSession


async def expected_customer(request: Request, session, consent_session_id: uuid.UUID) -> str | None:
    """The only customer subject allowed for this consent request, or None when it is not a demonstration one."""
    if not request.app.state.settings.demo_enabled:
        return None
    consent = (await session.execute(select(ConsentSession.organization_id, ConsentSession.credential_id)
                                     .where(ConsentSession.id == consent_session_id))).one_or_none()
    if consent is None:
        return None
    prefix = await session.scalar(select(DemoSession.fixture_prefix).where(
        DemoSession.organization_id == consent.organization_id,
        DemoSession.credential_ids.contains([{"credential_id": str(consent.credential_id)}])))
    return f"{prefix}_c1" if prefix else None


async def subject_allowed(request: Request, session, consent_session_id: uuid.UUID, subject: str | None) -> bool:
    expected = await expected_customer(request, session, consent_session_id)
    return expected is None or subject == expected


async def approver_allowed(request: Request, session, consent_session_id: uuid.UUID) -> bool:
    """For code issuance and exchange: whoever decided the consent must be the expected customer."""
    expected = await expected_customer(request, session, consent_session_id)
    if expected is None:
        return True
    approver = await session.scalar(select(ConsentSession.external_user_id).where(ConsentSession.id == consent_session_id))
    if approver is None:
        return True  # undecided: no code can exist yet
    subject = await session.scalar(select(ExternalUser.subject).where(ExternalUser.id == approver))
    return subject == expected
