"""Operational endpoints.

`/healthz` and `/readyz` are deliberately different. A liveness probe that checks the database
turns a brief database outage into a rolling restart of every healthy API replica, which makes
the outage worse. Liveness answers "is this process working?"; readiness answers "should traffic
be sent here?", and only the second one is allowed to touch the database.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import Chunk, Document
from app.db.session import get_session

router = APIRouter(tags=["ops"])


@router.get("/healthz")
async def healthz() -> dict[str, str]:
    """Liveness. Touches nothing — if the process can answer, it is alive."""
    return {"status": "ok"}


@router.get("/readyz")
async def readyz(
    response: Response,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Readiness, plus a summary of what is actually in the index.

    The corpus summary is here rather than behind its own endpoint because the first question
    about a retrieval service that returns nothing useful is "is there anything in it?", and a
    readiness check that cannot answer that is only half useful.
    """
    settings = get_settings()
    try:
        documents = await session.execute(select(func.count()).select_from(Document))
        chunks = await session.execute(select(func.count()).select_from(Chunk))
        embedded = await session.execute(
            select(func.count()).select_from(Chunk).where(Chunk.embedding.is_not(None))
        )
    except Exception as exc:  # noqa: BLE001 - any database error means "not ready"
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {"status": "unavailable", "database": f"{type(exc).__name__}: {exc}"}

    return {
        "status": "ok",
        "database": "ok",
        "app": settings.app_name,
        "version": settings.version,
        "corpus": {
            "documents": int(documents.scalar_one()),
            "chunks": int(chunks.scalar_one()),
            "embedded_chunks": int(embedded.scalar_one()),
        },
        "embedding": {
            "provider": settings.embedding_provider,
            "model": settings.embedding_model,
            "dim": settings.embedding_dim,
        },
    }
