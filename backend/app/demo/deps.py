"""Visitor authentication. Separate cookie, separate routes: never an administrator, agent or customer principal."""
import uuid
from fastapi import Depends, Request
from app.core.errors import ApiError
from app.demo.models import DemoSession
from app.demo.sessions import visitor_csrf_for
from app.identity.admin_deps import CSRF_HEADER, origin_allowed
from app.identity.tokens import constant_time_equals

PRODUCTION_COOKIE = "__Host-warden_demo"
DEVELOPMENT_COOKIE = "warden_demo"


def cookie_name(production: bool) -> str:
    return PRODUCTION_COOKIE if production else DEVELOPMENT_COOKIE


def cookie_attributes(production: bool, max_age: int) -> dict:
    return {"httponly": True, "samesite": "strict", "secure": production, "path": "/", "max_age": max_age}


def request_id(request: Request) -> uuid.UUID:
    return uuid.UUID(request.state.request_id)


async def current_visitor(request: Request) -> DemoSession:
    token = request.cookies.get(cookie_name(request.app.state.settings.is_production))  # cookie only
    row = await request.app.state.demo.authenticate(token, request_id(request))
    request.state.demo_token = token
    return row


async def current_visitor_quiet(request: Request) -> DemoSession:
    """For the polled session read: authenticates without counting as activity, so an abandoned open tab still
    reaches the idle expiry."""
    token = request.cookies.get(cookie_name(request.app.state.settings.is_production))
    row = await request.app.state.demo.authenticate(token, request_id(request), touch=False)
    request.state.demo_token = token
    return row


async def visitor_mutation(request: Request, row: DemoSession = Depends(current_visitor)) -> DemoSession:
    if not origin_allowed(request):
        raise ApiError("csrf_failed")
    supplied = request.headers.get(CSRF_HEADER, "")
    if not supplied or not constant_time_equals(supplied, visitor_csrf_for(request.state.demo_token)):
        raise ApiError("csrf_failed")
    return row
