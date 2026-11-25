"""Fixtures for the concurrency tests: a single rolled-back session (edge cases)."""

from __future__ import annotations

import pytest
import pytest_asyncio
from app.tasks.infrastructure.unit_of_work import TasksUnitOfWork
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from tests.identity.integration.conftest import TEST_DATABASE_URL


@pytest_asyncio.fixture
async def rolled_back_uow():
    engine = create_async_engine(TEST_DATABASE_URL)
    try:
        async with engine.connect():
            pass
    except Exception:
        await engine.dispose()
        pytest.skip(f"No reachable test database at {TEST_DATABASE_URL}")
    async with engine.connect() as connection:
        outer = await connection.begin()
        factory = async_sessionmaker(
            connection, expire_on_commit=False, join_transaction_mode="create_savepoint"
        )
        async with TasksUnitOfWork(factory) as unit_of_work:
            yield unit_of_work
            await unit_of_work.rollback()
        await outer.rollback()
    await engine.dispose()
