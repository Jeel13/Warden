"""A real MerchantHub server for end-to-end tests, on the isolated `merchanthub_e2e` database.

Runs in-process in the `backend-tools` container (MerchantHub's package is mounted read-only at /hub) and
listens on a random local port. Warden talks to it over real HTTP. Development data is never touched."""

import asyncio
import os
import socket
import sys
from dataclasses import dataclass

import uvicorn
from sqlalchemy import text

HUB_PATH = "/hub"
E2E_DATABASE = "merchanthub_e2e"


@dataclass
class Hub:
    base_url: str
    settings: object
    engine: object
    passwords: dict[str, str]

    async def reset(self) -> None:
        from merchant_hub.database import session_factory
        from merchant_hub.seed import seed
        async with self.engine.begin() as conn:
            await conn.execute(text("TRUNCATE refunds, orders, customers CASCADE"))
        async with session_factory(self.engine)() as session:
            await seed(session, self.settings)

    async def sql(self, statement: str, **params):
        async with self.engine.begin() as conn:
            result = await conn.execute(text(statement), params)
            return result.all() if result.returns_rows else None


async def start_hub():
    if HUB_PATH not in sys.path:
        sys.path.insert(0, HUB_PATH)
    from merchant_hub.config import Settings
    from merchant_hub.database import create_engine, init_schema
    from merchant_hub.main import create_app

    settings = Settings(merchanthub_db_name=E2E_DATABASE)
    if settings.merchanthub_db_name != E2E_DATABASE:  # pragma: no cover - safety guard
        raise RuntimeError("refusing to run against a non-e2e MerchantHub database")
    engine = create_engine(settings)
    async with engine.begin() as conn:
        await conn.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
        await conn.execute(text("CREATE SCHEMA public"))
    await init_schema(engine)
    app = create_app(settings, engine)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", lifespan="off", access_log=False))
    task = asyncio.create_task(server.serve(sockets=[sock]))
    for _ in range(200):
        if server.started:
            break
        await asyncio.sleep(0.02)
    passwords = {"customer_001": os.environ["MERCHANTHUB_DEMO_CUSTOMER_001_PASSWORD"],
                 "customer_002": os.environ["MERCHANTHUB_DEMO_CUSTOMER_002_PASSWORD"]}
    hub = Hub(f"http://127.0.0.1:{port}", settings, engine, passwords)
    await hub.reset()
    return hub, server, task
