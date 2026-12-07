"""Shared pytest fixtures for async database sessions."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.db import Base, create_engine, create_session_factory


@pytest.fixture
async def db_engine() -> AsyncIterator[AsyncEngine]:
    """Provide an isolated in-memory async SQLite engine with schema created."""
    engine = create_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture
def session_factory(db_engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """Provide an async session factory bound to the test database engine."""
    return create_session_factory(db_engine)
