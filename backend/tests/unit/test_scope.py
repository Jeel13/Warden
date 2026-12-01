"""Foundation scope guard: no business, management, proxy, consent or token endpoints exist yet."""

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import load_settings
from app.main import create_app

FOUNDATION_ROUTES = {("/health/live", "GET"), ("/health/ready", "GET")}
# Routes explicitly approved by specifications. Add a route here only when its specification approves it.
# Specification 03: administrator authentication, agent identities and credentials, registry management.
# Specification 04: policy management. There is deliberately no evaluation endpoint and no delete.
# Specification 05: the gateway, one route for five methods. HEAD, OPTIONS and others are not served.
# Specification 06: agent control APIs (delegation requests, code exchange, task grants), customer sign-in and
# consent, and administrator delegation and task views.
# Specification 07: administrator approval list, detail and decisions, and the agent's own approval status.
# Specification 08: read-only administrator views (dashboard, gateway requests, audit events, budget breakdowns).
APPROVED_ROUTES: set[tuple[str, str]] = {
    ("/api/v1/auth/login", "POST"), ("/api/v1/auth/logout", "POST"), ("/api/v1/auth/me", "GET"),
    ("/api/v1/agents", "POST"), ("/api/v1/agents", "GET"), ("/api/v1/agents/{agent_id}", "GET"),
    ("/api/v1/agents/{agent_id}/suspend", "POST"), ("/api/v1/agents/{agent_id}/reactivate", "POST"),
    ("/api/v1/agents/{agent_id}/revoke", "POST"),
    ("/api/v1/agents/{agent_id}/credentials", "POST"), ("/api/v1/agents/{agent_id}/credentials", "GET"),
    ("/api/v1/agents/{agent_id}/credentials/{credential_id}/revoke", "POST"),
    ("/api/v1/services", "POST"), ("/api/v1/services", "GET"),
    ("/api/v1/services/{service_id}", "GET"), ("/api/v1/services/{service_id}", "PATCH"),
    ("/api/v1/services/{service_id}/endpoints", "POST"), ("/api/v1/services/{service_id}/endpoints", "GET"),
    ("/api/v1/services/{service_id}/endpoints/{endpoint_id}", "GET"),
    ("/api/v1/services/{service_id}/endpoints/{endpoint_id}", "PATCH"),
    ("/api/v1/policies", "POST"), ("/api/v1/policies", "GET"),
    ("/api/v1/policies/{policy_id}", "GET"), ("/api/v1/policies/{policy_id}", "PATCH"),
    ("/api/v1/policies/{policy_id}/disable", "POST"), ("/api/v1/policies/{policy_id}/enable", "POST"),
    ("/gateway/{service_slug}/{path:path}", "GET"), ("/gateway/{service_slug}/{path:path}", "POST"),
    ("/gateway/{service_slug}/{path:path}", "PUT"), ("/gateway/{service_slug}/{path:path}", "PATCH"),
    ("/gateway/{service_slug}/{path:path}", "DELETE"),
    ("/api/v1/agent/delegation-requests", "POST"), ("/api/v1/agent/delegation-requests/{request_id}", "GET"),
    ("/api/v1/agent/delegation-requests/{request_id}/exchange", "POST"),
    ("/api/v1/agent/task-grants", "POST"), ("/api/v1/agent/task-grants/{task_id}", "GET"),
    ("/api/v1/agent/task-grants/{task_id}/complete", "POST"),
    ("/api/v1/customer/login", "POST"), ("/api/v1/customer/logout", "POST"), ("/api/v1/customer/session", "GET"),
    ("/api/v1/customer/consents/{consent_id}", "GET"), ("/api/v1/customer/consents/{consent_id}/approve", "POST"),
    ("/api/v1/customer/consents/{consent_id}/reject", "POST"), ("/api/v1/customer/delegations", "GET"),
    ("/api/v1/customer/delegations/{delegation_id}/revoke", "POST"),
    ("/api/v1/delegations", "GET"), ("/api/v1/delegations/{delegation_id}", "GET"),
    ("/api/v1/delegations/{delegation_id}/revoke", "POST"),
    ("/api/v1/task-grants", "GET"), ("/api/v1/task-grants/{task_id}", "GET"), ("/api/v1/task-grants/{task_id}/revoke", "POST"),
    ("/api/v1/approvals", "GET"), ("/api/v1/approvals/{approval_id}", "GET"),
    ("/api/v1/approvals/{approval_id}/approve", "POST"), ("/api/v1/approvals/{approval_id}/reject", "POST"),
    ("/api/v1/agent/approvals/{approval_id}", "GET"),
    ("/api/v1/dashboard/summary", "GET"), ("/api/v1/dashboard/activity", "GET"),
    ("/api/v1/gateway-requests", "GET"), ("/api/v1/gateway-requests/{request_id}", "GET"),
    ("/api/v1/audit-events", "GET"), ("/api/v1/audit-events/{event_id}", "GET"),
    ("/api/v1/delegations/{delegation_id}/budget", "GET"), ("/api/v1/task-grants/{task_id}/budget", "GET"),
}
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


DEMO_ROUTES = {("/api/v1/demo/availability", "GET"), ("/api/v1/demo/session", "POST"), ("/api/v1/demo/session", "GET"),
               ("/api/v1/demo/session/end", "POST"), ("/api/v1/demo/steps/{step_id}", "POST"),
               ("/api/v1/demo/approvals/{approval_id}/{verb}", "POST"), ("/api/v1/demo/requests", "GET"),
               ("/api/v1/demo/requests/{api_request_id}", "GET"), ("/api/v1/demo/approvals/{approval_id}", "GET"),
               ("/api/v1/demo/delegation", "GET"), ("/api/v1/demo/audit", "GET")}


def test_demo_routes_are_mounted_only_when_enabled(set_env):
    """Specification 10: the hosted judge demonstration is off by default; when on, it adds exactly these routes."""
    assert not route_set(build(set_env)) & DEMO_ROUTES
    assert route_set(build(set_env, DEMO_ENABLED="true")) == FOUNDATION_ROUTES | APPROVED_ROUTES | DEMO_ROUTES


def test_docs_routes_appear_only_when_enabled(set_env):
    assert route_set(build(set_env, DOCS_ENABLED="true")) == FOUNDATION_ROUTES | APPROVED_ROUTES | DOC_ROUTES


@pytest.mark.parametrize(
    "method,path",
    [
        ("GET", "/gateway"),
        ("GET", "/gateway/"),
        ("GET", "/api/v1/gateway/merchanthub/products"),
        ("POST", "/api/v1/requests"),
        ("GET", "/api/v1/api-requests"),
        ("GET", "/api/v1/organizations"),
        ("POST", "/api/v1/admin/login"),
        ("POST", "/api/v1/tokens"),
        ("POST", "/api/v1/consent"),
        ("POST", "/api/v1/reset"),
        ("POST", "/api/v1/policies/evaluate/now"),
        ("POST", "/api/v1/evaluate"),
        ("POST", "/api/v1/authorize"),
        ("POST", "/api/v1/decisions"),
        ("GET", "/api/v1/policy-revisions"),
        ("GET", "/api/v1/audit"),
        ("POST", "/api/v1/gateway-requests/x/retry"),
        ("POST", "/api/v1/dashboard/reset"),
        ("PUT", "/api/v1/delegation"),
        ("POST", "/api/v1/tasks"),
        ("POST", "/api/v1/approvals/x/execute"),
        ("POST", "/api/v1/agent/approvals"),
        ("POST", "/api/v1/agent/approvals/x/approve"),
        ("POST", "/api/v1/approvals/x/retry"),
        ("POST", "/api/v1/approvals/x/reopen"),
        ("POST", "/api/v1/customer/register"),
        ("POST", "/api/v1/customer/password-reset"),
        ("POST", "/api/v1/oauth/token"),
        ("GET", "/.well-known/openid-configuration"),
        ("POST", "/api/v1/reconcile"),
        ("POST", "/api/v1/agents/00000000-0000-0000-0000-000000000000/tokens"),
        ("POST", "/api/v1/register"),
        ("POST", "/api/v1/auth/register"),
        ("POST", "/api/v1/auth/reset-password"),
        ("GET", "/internal/context/orders/1"),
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
    forbidden = ("/internal", "/admin", "/reset", "/seed")
    paths = {path for path, _ in route_set(build(set_env, DOCS_ENABLED="true"))}
    assert not [p for p in paths if p.startswith(forbidden)]
    assert {p for p in paths if p.startswith("/gateway")} == {"/gateway/{service_slug}/{path:path}"}


def test_approved_routes_never_offer_hard_deletes_or_public_management(set_env):
    routes = route_set(build(set_env))
    assert not [r for r in routes if r[1] in ("DELETE", "PUT") and not r[0].startswith("/gateway/")]
    first_segments = {path.split("/")[3] for path, _ in routes if path.startswith("/api/v1/")}
    assert first_segments == {"auth", "agents", "services", "policies", "agent", "customer", "delegations", "task-grants", "approvals", "dashboard", "gateway-requests", "audit-events"}  # "demo" only when DEMO_ENABLED
