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
from app.gateway.pipeline import GatewayPipeline
from app.gateway.router import router as gateway_router
from app.gateway.upstream import UpstreamClient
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
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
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
    app.state.gateway = GatewayPipeline(
        settings=settings, session_factory=app.state.session_factory, upstream=upstream)

    install_error_handlers(app)
    app.include_router(health_router)
    app.include_router(auth_router)
    app.include_router(agents_router)
    app.include_router(registry_router)
    app.include_router(policies_router)
    app.include_router(gateway_router)
    app.add_middleware(RequestContextMiddleware)
    return app
