"""Foundation scope guard: no business, management, proxy, consent or token endpoints exist yet."""

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import load_settings
from app.main import create_app

FOUNDATION_ROUTES = {("/health/live", "GET"), ("/health/ready", "GET")}
# Routes explicitly approved by later specifications. Specification 02 adds none: the registry
# management API is a service layer only, and its routers are written in Specification 03 behind
# administrator authentication. Add a route here only when its specification approves it.
APPROVED_ROUTES: set[tuple[str, str]] = set()
DOC_ROUTES = {("/docs", "GET"), ("/docs/oauth2-redirect", "GET"), ("/redoc", "GET"), ("/openapi.json", "GET")}


def build(set_env, **env):
    set_env(**env)
    engine = create_async_engine("postgresql+psycopg://u:p@127.0.0.1:1/x")  # lazy, never connects here
    return create_app(load_settings(), engine=engine)


def flatten(routes):
    """Yield leaf routes. FastAPI wraps included routers lazily, so descend into them."""
    for route in routes:
        inner = getattr(route, "original_router", None)
        if inner is not None:
            yield from flatten(inner.routes)
        else:
            yield route


def route_set(app):
    return {
        (route.path, method)
        for route in flatten(app.routes)
        for method in getattr(route, "methods", set()) - {"HEAD", "OPTIONS"}
    }


def test_only_foundation_routes_registered(set_env):
    assert route_set(build(set_env)) == FOUNDATION_ROUTES | APPROVED_ROUTES


def test_docs_routes_appear_only_when_enabled(set_env):
    assert route_set(build(set_env, DOCS_ENABLED="true")) == FOUNDATION_ROUTES | APPROVED_ROUTES | DOC_ROUTES


@pytest.mark.parametrize(
    "method,path",
    [
        ("GET", "/gateway/merchanthub/orders/1"),
        ("POST", "/gateway/merchanthub/orders/1/refund"),
        ("GET", "/api/v1/organizations"),
        ("POST", "/api/v1/agents"),
        ("POST", "/api/v1/tokens"),
        ("POST", "/api/v1/admin/login"),
        ("POST", "/api/v1/consent"),
        ("POST", "/api/v1/reset"),
        ("GET", "/api/v1/services"),
        ("POST", "/api/v1/services"),
        ("GET", "/api/v1/services/00000000-0000-0000-0000-000000000000"),
        ("PATCH", "/api/v1/services/00000000-0000-0000-0000-000000000000"),
        ("POST", "/api/v1/services/00000000-0000-0000-0000-000000000000/endpoints"),
        ("GET", "/api/v1/services/00000000-0000-0000-0000-000000000000/endpoints"),
        ("PATCH", "/api/v1/services/00000000-0000-0000-0000-000000000000/endpoints/00000000-0000-0000-0000-000000000000"),
        ("POST", "/api/v1/policies"),
        ("POST", "/api/v1/approvals"),
        ("POST", "/api/v1/agents"),
        ("POST", "/internal/reset"),
        ("GET", "/"),
    ],
)
async def test_future_endpoints_return_404_envelope(set_env, method, path):
    app = build(set_env)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        r = await client.request(method, path)
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "not_found"


def test_no_later_specification_route_prefix_is_mounted(set_env):
    forbidden = ("/gateway", "/api", "/internal", "/admin", "/reset", "/seed")
    paths = {path for path, _ in route_set(build(set_env, DOCS_ENABLED="true"))}
    assert not [p for p in paths if p.startswith(forbidden)]
