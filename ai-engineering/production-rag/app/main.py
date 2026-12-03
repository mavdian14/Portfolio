"""Application entry point."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api import documents, ops, search
from app.config import get_settings

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    logging.basicConfig(
        level=settings.log_level.upper(),
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )
    logger.info(
        "%s %s starting | embedding=%s/%s dim=%d",
        settings.app_name,
        settings.version,
        settings.embedding_provider,
        settings.embedding_model,
        settings.embedding_dim,
    )
    yield
    logger.info("%s shutting down", settings.app_name)


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="production-rag",
        version=settings.version,
        description=(
            "An evidence-backed retrieval service for supply-chain policy. "
            "Every answer cites the passages it came from, and the retriever is measured "
            "rather than asserted."
        ),
        lifespan=lifespan,
    )
    app.include_router(ops.router)
    app.include_router(documents.router)
    app.include_router(search.router)
    return app


app = create_app()
