"""FastAPI dependencies.

Everything a route needs arrives through one of these, so no handler constructs its own
session, client or settings. That is what makes the routes testable: a test overrides one
function and the whole graph follows.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated, TypeAlias

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_settings
from app.db.session import get_sessionmaker
from app.llm.base import BaseClient


async def db_session() -> AsyncIterator[AsyncSession]:
    """One session per request, closed when the request ends."""
    async with get_sessionmaker()() as session:
        yield session


def settings_dep() -> Settings:
    return get_settings()


def llm_client(request: Request) -> BaseClient:
    """The provider client built once at startup and stored on app.state.

    Not constructed per request: the SDK clients hold connection pools, and rebuilding one
    per request would throw away the pool every time.
    """
    client = getattr(request.app.state, "llm", None)
    if client is None:  # pragma: no cover - lifespan always sets it
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="LLM client not initialised",
        )
    return client


# The API-key dependency lives in `app.api.ratelimit` rather than here, because it needs a
# database session and a settings object and this module is the one that provides them. Putting
# it here would make ratelimit -> deps -> ratelimit a cycle.

SessionDep: TypeAlias = Annotated[AsyncSession, Depends(db_session)]
SettingsDep: TypeAlias = Annotated[Settings, Depends(settings_dep)]
ClientDep: TypeAlias = Annotated[BaseClient, Depends(llm_client)]
