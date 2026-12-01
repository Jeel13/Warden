import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings, get_settings
from app.core.database import create_engine, create_session_factory
from app.core.errors import install_error_handlers
from app.core.health import router as health_router
from app.core.logging import configure_logging
from app.core.middleware import RequestContextMiddleware
from app.delegation import models as _delegation_models  # noqa: F401  (registers tables referenced by foreign keys)
from app.gateway import models as _gateway_models  # noqa: F401
from app.approvals import models as _approval_models  # noqa: F401
from app.demo import models as _demo_models  # noqa: F401
from app.gateway.pipeline import GatewayPipeline
from app.gateway.router import router as gateway_router
from app.gateway.upstream import UpstreamClient
from app.delegation.assertions import AssertionVerifier
from app.delegation.identity_client import IdentityClient
from app.approvals.router import router as approvals_router
from app.dashboard.router import router as dashboard_router
from app.gateway.router_admin import router as gateway_requests_router
from app.audit.router import router as audit_router
from app.delegation.router_admin import router as delegation_admin_router
from app.delegation.router_agent import router as agent_control_router
from app.delegation.router_customer import router as customer_router
from app.identity.ratelimit import LoginRateLimiter
from app.services.router import router as registry_router
from app.identity.router_agents import router as agents_router
from app.identity.router_auth import router as auth_router
from app.policies.router import router as policies_router


def create_app(
    settings: Settings | None = None, engine: AsyncEngine | None = None,
    upstream_transport: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    """Build the application. `engine` and `upstream_transport` are overridden by tests only."""
    settings = settings or get_settings()
    configure_logging(settings.log_level)
    owns_engine = engine is None
    engine = engine or create_engine(settings)

    upstream = UpstreamClient(transport=upstream_transport)

    @asynccontextmanager
    async def lifespan(app_: FastAPI) -> AsyncIterator[None]:
        if settings.demo_enabled:
            await app_.state.demo.claim_single_process()  # raises (and the worker exits) if another process holds it
            try:  # a crashed session must not keep the exclusive slot: its in-memory credentials are gone
                await app_.state.demo.recover()
            except Exception:
                logging.getLogger("warden.demo").warning("demo.recovery_failed", extra={"event": "demo.recovery_failed"})
        yield
        if settings.demo_enabled:
            await app_.state.demo.runner.aclose()
            await app_.state.demo.release_single_process()
        await upstream.aclose()
        if owns_engine:
            await engine.dispose()

    docs_on = settings.docs_enabled
    app = FastAPI(
        title="Warden",
        lifespan=lifespan,
        docs_url="/docs" if docs_on else None,
        redoc_url="/redoc" if docs_on else None,
        openapi_url="/openapi.json" if docs_on else None,
    )
    app.state.settings = settings
    app.state.engine = engine
    app.state.session_factory = create_session_factory(engine)
    app.state.login_limiter = LoginRateLimiter()
    app.state.upstream = upstream
    app.state.customer_login_limiter = LoginRateLimiter()
    app.state.identity = IdentityClient(settings, upstream)
    app.state.assertion_verifier = AssertionVerifier(
        verify_key_b64=settings.merchanthub_identity_verify_key, issuer=settings.identity_issuer, audience=settings.identity_audience)
    app.state.gateway = GatewayPipeline(
        settings=settings, session_factory=app.state.session_factory, upstream=upstream, identity=app.state.identity)

    if settings.demo_enabled:
        from app.demo.router import router as demo_router
        from app.demo.sessions import DemoService
        app.state.demo = DemoService(app)
        app.include_router(demo_router)
    install_error_handlers(app)
    app.include_router(health_router)
    app.include_router(auth_router)
    app.include_router(agents_router)
    app.include_router(registry_router)
    app.include_router(policies_router)
    app.include_router(agent_control_router)
    app.include_router(customer_router)
    app.include_router(delegation_admin_router)
    app.include_router(approvals_router)
    app.include_router(dashboard_router)
    app.include_router(gateway_requests_router)
    app.include_router(audit_router)
    app.include_router(gateway_router)
    app.add_middleware(RequestContextMiddleware)
    return app
