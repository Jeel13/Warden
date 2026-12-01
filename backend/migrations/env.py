import asyncio

from alembic import context
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import load_settings
from app.core.database import Base
from app.organizations import models  # noqa: F401  (registers tables on Base.metadata)
from app.services import models as service_models  # noqa: F401
from app.audit import models as audit_models  # noqa: F401
from app.identity import models as identity_models  # noqa: F401
from app.policies import models as policy_models  # noqa: F401
from app.gateway import models as gateway_models  # noqa: F401
from app.delegation import models as delegation_models  # noqa: F401
from app.approvals import models as approval_models  # noqa: F401
from app.demo import models as demo_models  # noqa: F401

target_metadata = Base.metadata


def _do_run(connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata)
    with context.begin_transaction():
        context.run_migrations()


async def _run_online() -> None:
    engine = create_async_engine(load_settings().database_url)
    try:
        async with engine.connect() as connection:
            await connection.run_sync(_do_run)
    finally:
        await engine.dispose()


if context.is_offline_mode():
    raise RuntimeError("Offline migrations are not supported.")
asyncio.run(_run_online())
