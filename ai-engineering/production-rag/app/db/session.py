"""Database session management.

One engine for the process. `expire_on_commit=False` so that a row returned from a write can be
read after the transaction closes — without it, touching an attribute after `commit()` triggers
a lazy refresh and, in async code, a `MissingGreenlet` error that reads like a bug in the model.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import get_settings

_settings = get_settings()

engine = create_async_engine(
    _settings.database_url,
    echo=_settings.database_echo,
    # A pooled connection that has been idle past the server's timeout is dead but not closed.
    # `pool_pre_ping` turns the resulting error into a reconnect.
    pool_pre_ping=True,
)

SessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


async def get_session() -> AsyncIterator[AsyncSession]:
    """FastAPI dependency: one session per request, rolled back on an unhandled error."""
    async with SessionLocal() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise


__all__ = ["SessionLocal", "engine", "get_session"]
