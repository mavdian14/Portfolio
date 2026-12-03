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

from app.api.deps import get_embedder
from app.config import get_settings
from app.db.models import Chunk, Document
from app.db.session import get_session
from app.embedding.base import BaseEmbedder

router = APIRouter(tags=["ops"])


@router.get("/healthz")
async def healthz() -> dict[str, str]:
    """Liveness. Touches nothing — if the process can answer, it is alive."""
    return {"status": "ok"}


@router.get("/readyz")
async def readyz(
    response: Response,
    session: AsyncSession = Depends(get_session),
    embedder: BaseEmbedder = Depends(get_embedder),
) -> dict[str, Any]:
    """Readiness, plus a summary of what is actually in the index.

    The corpus summary is here rather than behind its own endpoint because the first question
    about a retrieval service that returns nothing useful is "is there anything in it?".

    `stale_embeddings` is the number worth watching. It counts chunks embedded with a *different*
    model than the one currently configured. Those vectors are still valid arrays and still
    return results — just results from the wrong region of the space, with no error anywhere.
    A non-zero value here is the only warning you get.
    """
    settings = get_settings()
    try:
        documents = await session.execute(select(func.count()).select_from(Document))
        chunks = await session.execute(select(func.count()).select_from(Chunk))
        embedded = await session.execute(
            select(func.count()).select_from(Chunk).where(Chunk.embedding.is_not(None))
        )
        current = await session.execute(
            select(func.count())
            .select_from(Chunk)
            .where(Chunk.embedding_model == embedder.model_name)
        )
    except Exception as exc:  # noqa: BLE001 - any database error means "not ready"
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {"status": "unavailable", "database": f"{type(exc).__name__}: {exc}"}

    embedded_count = int(embedded.scalar_one())
    current_count = int(current.scalar_one())

    return {
        "status": "ok",
        "database": "ok",
        "app": settings.app_name,
        "version": settings.version,
        "corpus": {
            "documents": int(documents.scalar_one()),
            "chunks": int(chunks.scalar_one()),
            "embedded_chunks": embedded_count,
            "embedded_with_current_model": current_count,
            "stale_embeddings": embedded_count - current_count,
        },
        "embedding": {
            "provider": settings.embedding_provider,
            # The resolved model, not the setting: `embedding_model` is optional and `None`
            # means "the provider's default", so reporting the raw setting would say `null`
            # while an embedder is in use.
            "model": embedder.model_name,
            "dim": settings.embedding_dim,
        },
    }
