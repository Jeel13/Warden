from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession


@asynccontextmanager
async def transaction(request: Request) -> AsyncIterator[AsyncSession]:
    """One explicit transaction per unit of work: commits on success, rolls back on any exception.

    Mutations and their audit events share it. No transaction is held across network calls."""
    async with request.app.state.session_factory() as session, session.begin():
        yield session
