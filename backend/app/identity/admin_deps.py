"""FastAPI dependencies for administrator authentication.

`current_admin` is for reads. `admin_mutation` adds origin and CSRF checks for state changes."""

from fastapi import Depends, Request

from app.core.errors import ApiError
from app.identity.admin_auth import AdminPrincipal, cookie_name, lookup_session
from app.identity.tokens import constant_time_equals, csrf_token_for

CSRF_HEADER = "x-csrf-token"


def origin_allowed(request: Request) -> bool:
    """Exactly one Origin header, equal to a configured origin. A missing Origin is rejected."""
    origins = request.headers.getlist("origin")
    return len(origins) == 1 and origins[0] in request.app.state.settings.allowed_origins


async def current_admin(request: Request) -> AdminPrincipal:
    settings = request.app.state.settings
    token = request.cookies.get(cookie_name(settings.is_production))  # cookie only, never Authorization
    async with request.app.state.session_factory() as session:
        principal = await lookup_session(session, token)
    if principal is None:
        raise ApiError("unauthorized", headers={"WWW-Authenticate": "Cookie"})
    request.state.session_token = token
    return principal


async def admin_mutation(request: Request, principal: AdminPrincipal = Depends(current_admin)) -> AdminPrincipal:
    if not origin_allowed(request):
        raise ApiError("csrf_failed")
    supplied = request.headers.get(CSRF_HEADER, "")
    if not supplied or not constant_time_equals(supplied, csrf_token_for(request.state.session_token)):
        raise ApiError("csrf_failed")
    return principal
