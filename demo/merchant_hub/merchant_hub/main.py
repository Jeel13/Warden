import logging
import sys

from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine

from merchant_hub import errors
from merchant_hub.config import Settings, load_settings
from merchant_hub.database import create_engine, session_factory
from merchant_hub.identity import AssertionSigner
from merchant_hub.routes import router
from merchant_hub.demo_fixtures import router as demo_fixtures_router
from merchant_hub.security import AccessLogMiddleware, CredentialMiddleware


def create_app(settings: Settings | None = None, engine: AsyncEngine | None = None) -> FastAPI:
    settings = settings or load_settings()
    logging.basicConfig(stream=sys.stdout, level=settings.log_level.upper(), format="%(asctime)s %(levelname)s %(name)s %(message)s")
    engine = engine or create_engine(settings)
    app = FastAPI(title="MerchantHub (demo)", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.engine = engine
    app.state.session_factory = session_factory(engine)
    app.state.signer = AssertionSigner(settings)
    errors.install(app)
    app.include_router(router)
    app.include_router(demo_fixtures_router)
    # The credential check wraps every route. Only GET /health is reachable without it.
    app.add_middleware(CredentialMiddleware, credential=settings.merchanthub_service_credential.get_secret_value())
    app.add_middleware(AccessLogMiddleware)
    return app
