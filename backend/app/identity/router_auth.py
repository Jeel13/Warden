
from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import select

from app.audit.service import AuditContext, audit, parse_request_id
from app.core.errors import ApiError
from app.core.transaction import transaction
from app.identity.admin_auth import (
    AdminPrincipal, cookie_attributes, cookie_name, create_session, revoke_session,
)
from app.identity.admin_deps import admin_mutation, current_admin, origin_allowed
from app.identity.models import Administrator
from app.identity.passwords import verify_password
from app.identity.schemas import AdminInfo, LoginRequest, OrganizationInfo, SessionInfo
from app.identity.tokens import csrf_token_for
from app.organizations.models import Organization

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


def _ctx(request: Request, actor_type: str, actor_id=None) -> AuditContext:
    return AuditContext(actor_type, actor_id, parse_request_id(getattr(request.state, "request_id", None)))


async def _session_info(request: Request, principal: AdminPrincipal, token: str, expires_at=None) -> dict:
    async with request.app.state.session_factory() as session:
        org = await session.scalar(select(Organization).where(Organization.id == principal.organization_id))
    return SessionInfo(
        administrator=AdminInfo(id=principal.administrator_id, username=principal.username),
        organization=OrganizationInfo(id=org.id, slug=org.slug, name=org.name),
        csrf_token=csrf_token_for(token),
        expires_at=expires_at,
    ).model_dump(mode="json")


@router.post("/login")
async def login(request: Request, body: LoginRequest) -> JSONResponse:
    settings, limiter = request.app.state.settings, request.app.state.login_limiter
    if not origin_allowed(request):
        raise ApiError("csrf_failed")
    address = request.client.host if request.client else "unknown"
    wait = limiter.retry_after(address, body.username)
    if wait is not None:
        raise ApiError("rate_limited", headers={"Retry-After": str(wait)})

    username = body.username.strip().lower()
    async with request.app.state.session_factory() as session:
        admin = await session.scalar(select(Administrator).where(Administrator.username == username))
    usable = admin is not None and admin.enabled
    # Always one Argon2 verification, so unknown and disabled accounts cost the same as wrong passwords.
    if not verify_password(admin.password_hash if usable else None, body.password):
        limiter.record_failure(address, body.username)
        async with transaction(request) as session:  # its own committed transaction: the request still fails
            await audit.record(
                session, _ctx(request, "anonymous", admin.id if admin else None),
                organization_id=admin.organization_id if admin else None, event_type="auth.login_failed",
            )
        raise ApiError("invalid_credentials")

    limiter.record_success(address, body.username)
    async with transaction(request) as session:
        token, row = await create_session(session, admin)
        await audit.record(
            session, _ctx(request, "admin", admin.id), organization_id=admin.organization_id,
            event_type="auth.login_succeeded", target_type="admin_session", target_id=row.id,
        )
    principal = AdminPrincipal(admin.id, admin.organization_id, row.id, admin.username)
    response = JSONResponse(await _session_info(request, principal, token, row.expires_at))
    response.set_cookie(cookie_name(settings.is_production), token, **cookie_attributes(settings.is_production))
    return response


@router.post("/logout", status_code=204)
async def logout(request: Request, principal: AdminPrincipal = Depends(admin_mutation)) -> Response:
    settings = request.app.state.settings
    async with transaction(request) as session:
        await revoke_session(session, principal.session_id)
        await audit.record(
            session, _ctx(request, "admin", principal.administrator_id), organization_id=principal.organization_id,
            event_type="auth.logout", target_type="admin_session", target_id=principal.session_id,
        )
    response = Response(status_code=204)
    response.delete_cookie(
        cookie_name(settings.is_production), path="/", secure=settings.is_production, httponly=True, samesite="strict"
    )
    return response


@router.get("/me")
async def me(request: Request, principal: AdminPrincipal = Depends(current_admin)) -> dict:
    return await _session_info(request, principal, request.state.session_token)
