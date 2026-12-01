"""Customer-facing routes: sign-in through the trusted identity provider, consent and own delegations.

Customer sessions are separate from administrator sessions and agent credentials. Passwords are forwarded
to MerchantHub and never stored, logged or audited."""

import logging
import uuid

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.audit.service import AuditContext, audit, parse_request_id
from app.core.errors import ApiError
from app.core.strictbody import read_model
from app.core.transaction import transaction
from app.delegation import service
from app.delegation.assertions import AssertionInvalid
from app.delegation.customer_auth import (
    CustomerPrincipal, cookie_attributes, cookie_name, create_customer_session, current_customer, customer_mutation,
)
from app.delegation.identity_client import IdentityRejected, IdentityUnavailable
from app.delegation.models import ConsentSession, CustomerSession, ExternalUser, UsedAssertion
from app.delegation.schemas import ConsentDecision, CustomerLogin, DelegationRead
from app.demo import consent_guard
from app.identity.admin_deps import origin_allowed
from app.identity.tokens import customer_csrf_token_for
from app.organizations.models import Organization

router = APIRouter(prefix="/api/v1/customer", tags=["customer"])
security_log = logging.getLogger("warden.security")


def _request_id(request: Request) -> uuid.UUID:
    return uuid.UUID(request.state.request_id)


def _customer_ctx(request: Request, external_user_id: uuid.UUID) -> AuditContext:
    # Customers are audited with actor type "customer" and their external-user ID (never the login name).
    return AuditContext("customer", external_user_id, parse_request_id(getattr(request.state, "request_id", None)))


def _fail(request: Request, reason: str) -> ApiError:
    security_log.warning("customer.login_failed", extra={"request_id": request.state.request_id, "event": "customer.login_failed", "reason": reason})
    return ApiError("invalid_credentials")


@router.post("/login")
async def login(request: Request):
    settings = request.app.state.settings
    if not origin_allowed(request):
        raise ApiError("csrf_failed")
    body = await read_model(request, CustomerLogin)
    limiter = request.app.state.customer_login_limiter
    address = request.client.host if request.client else "unknown"
    wait = limiter.retry_after(address, body.username)
    if wait is not None:
        raise ApiError("rate_limited", headers={"Retry-After": str(wait)})

    # Resolve the organization: from the consent session (consent sign-in) or the organization slug (management).
    async with request.app.state.session_factory() as session:
        if body.consent_session_id is not None:
            consent = await session.scalar(select(ConsentSession).where(ConsentSession.id == body.consent_session_id))
            usable = consent is not None and consent.status == "pending" and consent.expires_at > service.now()
            org_id = consent.organization_id if usable else None
            not_after = consent.expires_at if usable else None
        else:
            org_id = await session.scalar(select(Organization.id).where(Organization.slug == body.organization_slug)) if body.organization_slug else None
            not_after = None
    if org_id is None:
        limiter.record_failure(address, body.username)
        raise _fail(request, "no_context")
    purpose = "consent" if body.consent_session_id is not None else "manage"
    try:
        token = await request.app.state.identity.request_assertion(
            username=body.username, password=body.password, purpose=purpose,
            consent_session_id=body.consent_session_id, request_id=_request_id(request))
    except IdentityRejected:
        limiter.record_failure(address, body.username)
        async with transaction(request) as session:
            await audit.record(session, AuditContext("anonymous", None, _request_id(request)), organization_id=org_id,
                               event_type="customer.login_failed", target_type="consent_session" if body.consent_session_id else None,
                               target_id=body.consent_session_id)
        raise _fail(request, "rejected") from None
    except IdentityUnavailable:
        raise ApiError("dependency_unavailable") from None
    try:
        identity = request.app.state.assertion_verifier.verify(token, purpose=purpose, consent_session_id=body.consent_session_id)
    except AssertionInvalid as exc:
        raise _fail(request, f"assertion_{exc.reason}") from None

    if body.consent_session_id is not None:  # hosted demonstration: only the session's own fictional customer
        async with request.app.state.session_factory() as session:
            allowed = await consent_guard.subject_allowed(request, session, body.consent_session_id, identity.subject)
        if not allowed:
            limiter.record_failure(address, body.username)
            async with transaction(request) as session:
                await audit.record(session, AuditContext("anonymous", None, _request_id(request)), organization_id=org_id,
                                   event_type="customer.login_failed", target_type="consent_session",
                                   target_id=body.consent_session_id, metadata={"reason": "demo_customer_mismatch"})
            raise _fail(request, "demo_customer_mismatch")
    try:
        async with transaction(request) as session:
            session.add(UsedAssertion(jti=identity.jti, expires_at=service.now()))  # replay protection: one use per jti
            await session.flush()
            user = await session.scalar(select(ExternalUser).where(
                ExternalUser.organization_id == org_id, ExternalUser.issuer == identity.issuer, ExternalUser.subject == identity.subject))
            if user is None:
                user = ExternalUser(organization_id=org_id, issuer=identity.issuer, subject=identity.subject)
                session.add(user)
                await session.flush()
            session_token, row = await create_customer_session(
                session, organization_id=org_id, external_user_id=user.id, consent_session_id=body.consent_session_id, not_after=not_after)
            await audit.record(session, _customer_ctx(request, user.id), organization_id=org_id, event_type="customer.login_succeeded",
                               target_type="customer_session", target_id=row.id, metadata={"purpose": purpose})
    except IntegrityError:
        raise _fail(request, "assertion_replay") from None
    limiter.record_success(address, body.username)
    response = JSONResponse({"subject": identity.subject, "csrf_token": customer_csrf_token_for(session_token),
                             "consent_session_id": str(body.consent_session_id) if body.consent_session_id else None,
                             "expires_at": row.expires_at.isoformat()})
    response.set_cookie(cookie_name(settings.is_production), session_token, **cookie_attributes(settings.is_production))
    return response


@router.get("/session")
async def session_info(request: Request, customer: CustomerPrincipal = Depends(current_customer)):
    return {"subject": customer.subject, "csrf_token": customer_csrf_token_for(request.state.customer_session_token),
            "consent_session_id": str(customer.consent_session_id) if customer.consent_session_id else None}


@router.post("/logout", status_code=204)
async def logout(request: Request, customer: CustomerPrincipal = Depends(customer_mutation)):
    settings = request.app.state.settings
    async with transaction(request) as session:
        row = await session.get(CustomerSession, customer.session_id)
        row.revoked_at = service.now()
    response = Response(status_code=204)
    response.delete_cookie(cookie_name(settings.is_production), path="/", secure=settings.is_production, httponly=True, samesite="strict")
    return response


@router.get("/consents/{consent_id}")
async def view_consent(request: Request, consent_id: uuid.UUID, customer: CustomerPrincipal = Depends(current_customer)):
    async with transaction(request) as session:
        return await service.consent_view(session, customer, consent_id)


async def _decide(request: Request, consent_id: uuid.UUID, customer: CustomerPrincipal, approve: bool):
    body = await read_model(request, ConsentDecision)
    async with request.app.state.session_factory() as session:  # defense in depth behind the sign-in check
        if not await consent_guard.subject_allowed(request, session, consent_id, customer.subject):
            raise ApiError("invalid_transition")
    entitled, active = None, False
    if approve:  # current, authoritative entitlements: fetched before the transaction, never held across it
        try:
            ent = await request.app.state.identity.entitlements(customer.subject, _request_id(request))
        except IdentityUnavailable:
            raise ApiError("dependency_unavailable") from None
        entitled, active = ent.operations, ent.active
    async with transaction(request) as session:
        row, delegation = await service.decide(
            session, customer, consent_id, approve=approve, shown_scope_hash=body.scope_hash, entitled=entitled,
            customer_active=active, ctx=_customer_ctx(request, customer.external_user_id))
        return {"id": str(row.id), "status": row.status, "delegation_id": str(delegation.id) if delegation else None}


@router.post("/consents/{consent_id}/approve")
async def approve(request: Request, consent_id: uuid.UUID, customer: CustomerPrincipal = Depends(customer_mutation)):
    return await _decide(request, consent_id, customer, True)


@router.post("/consents/{consent_id}/reject")
async def reject(request: Request, consent_id: uuid.UUID, customer: CustomerPrincipal = Depends(customer_mutation)):
    return await _decide(request, consent_id, customer, False)


@router.get("/delegations", response_model=list[DelegationRead])
async def own_delegations(request: Request, limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0),
                          customer: CustomerPrincipal = Depends(current_customer)):
    async with transaction(request) as session:
        rows = await service.list_delegations(session, customer.organization_id, external_user_id=customer.external_user_id,
                                              limit=limit, offset=offset)
        return [await service.delegation_read(session, d) for d in rows]


@router.post("/delegations/{delegation_id}/revoke", response_model=DelegationRead)
async def revoke_own(request: Request, delegation_id: uuid.UUID, customer: CustomerPrincipal = Depends(customer_mutation)):
    async with transaction(request) as session:
        row = await service.revoke_delegation(session, customer.organization_id, delegation_id, by="customer",
                                              ctx=_customer_ctx(request, customer.external_user_id),
                                              external_user_id=customer.external_user_id)
        return await service.delegation_read(session, row)
