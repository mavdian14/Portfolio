"""Shared test fixtures.

Two things here are deliberate:

* The database URL is set **before** `app.config` is imported, because `get_settings` is cached
  and `app.db.session` builds its engine at import time. Setting it later would silently point
  the suite at the development database.
* The schema is built from `Base.metadata`, not by running Alembic. Migrations are verified
  separately and deliberately (`test_migrations.py`), so the suite does not pay the cost of an
  Alembic run on every test session — and a bug in a migration shows up as a migration failure
  rather than as a mysterious fixture error.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator

# Must precede any `app.*` import.
TEST_DATABASE_URL = "postgresql+asyncpg://localhost:5432/production_rag_test"
os.environ["DATABASE_URL"] = TEST_DATABASE_URL
os.environ.setdefault("CHUNK_MAX_TOKENS", "800")

import pytest  # noqa: E402
from httpx import ASGITransport, AsyncClient  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine  # noqa: E402

from app.db.models import Base  # noqa: E402
from app.db.session import SessionLocal  # noqa: E402


@pytest.fixture(scope="session")
async def schema() -> AsyncIterator[None]:
    """Create the schema once for the whole session."""
    engine = create_async_engine(TEST_DATABASE_URL)
    async with engine.begin() as connection:
        await connection.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        await connection.run_sync(Base.metadata.drop_all)
        await connection.run_sync(Base.metadata.create_all)
    yield
    await engine.dispose()


@pytest.fixture(autouse=True)
async def clean_tables(schema: None) -> AsyncIterator[None]:
    """Empty the tables after each test.

    After, not before: when a test fails, the rows it created are still there to inspect, which
    is usually faster than re-running it under a debugger.
    """
    yield
    async with SessionLocal() as session:
        await session.execute(text("TRUNCATE chunks, documents RESTART IDENTITY CASCADE"))
        await session.commit()


@pytest.fixture
async def client() -> AsyncIterator[AsyncClient]:
    """An HTTP client wired straight to the ASGI app — no server, no port, no sockets."""
    from app.main import app

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as http_client:
        yield http_client


@pytest.fixture
async def session() -> AsyncIterator[AsyncSession]:
    """A database session for tests that drive the pipeline directly."""
    async with SessionLocal() as db_session:
        yield db_session
