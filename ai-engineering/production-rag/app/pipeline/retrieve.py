"""Retrieval: query in, ranked chunks out.

The design point worth stating: **a search that returns nothing because the corpus is not
embedded and a search that returns nothing because nothing matched are different events**, and
they look identical from the outside. This module distinguishes them and says which happened.
That is the difference between a five-minute diagnosis and an afternoon.
"""

from __future__ import annotations

import logging
import time
import uuid
from dataclasses import dataclass, field

from sqlalchemy.ext.asyncio import AsyncSession

from app.db import repo
from app.embedding.base import BaseEmbedder

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RetrievedChunk:
    """One chunk, with everything a citation needs.

    The provenance fields travel with the result rather than being looked up later: this corpus is
    redistributed publicly, so an answer should be able to say where its evidence came from and
    under what licence without a second query.
    """

    rank: int
    score: float
    chunk_id: int
    document_id: uuid.UUID
    document_title: str
    doc_version: str | None
    publisher: str | None
    licence: str | None
    source_url: str | None
    heading_path: str
    text: str
    token_count: int


@dataclass(frozen=True)
class RetrievalResult:
    query: str
    k: int
    embedding_model: str
    latency_ms: int
    results: list[RetrievedChunk] = field(default_factory=list)
    query_id: int | None = None
    #: Set when the search could not have worked, as opposed to when it worked and found nothing.
    warning: str | None = None


async def retrieve(
    session: AsyncSession,
    *,
    query: str,
    k: int,
    embedder: BaseEmbedder,
    log: bool = True,
) -> RetrievalResult:
    """Embed `query` and return the `k` nearest chunks."""
    started = time.perf_counter()

    vector = await embedder.embed_query(query)
    rows = await repo.search_chunks(session, embedding=vector, model_name=embedder.model_name, k=k)

    results = [
        RetrievedChunk(
            rank=rank,
            score=score,
            chunk_id=chunk.id,
            document_id=chunk.document_id,
            document_title=chunk.document.title,
            doc_version=chunk.document.doc_version,
            publisher=chunk.document.publisher,
            licence=chunk.document.licence,
            source_url=chunk.document.source_url,
            heading_path=chunk.heading_path,
            text=chunk.text,
            token_count=chunk.token_count,
        )
        for rank, (chunk, score) in enumerate(rows, start=1)
    ]

    latency_ms = int((time.perf_counter() - started) * 1000)

    warning: str | None = None
    if not results:
        embedded = await repo.count_embeddings_by_model(session)
        if not embedded:
            warning = (
                "no chunks are embedded — the corpus has been ingested but not embedded; "
                "run: python -m scripts.embed_corpus"
            )
        else:
            models = ", ".join(f"{name or 'unknown'} ({count})" for name, count in embedded)
            warning = (
                f"no chunks are embedded with {embedder.model_name!r}; the index holds vectors "
                f"from: {models}. Re-embed with: python -m scripts.embed_corpus"
            )

    query_id: int | None = None
    if log:
        record = await repo.create_query(
            session,
            text=query,
            top_k=k,
            embedding_model=embedder.model_name,
            result_count=len(results),
            latency_ms=latency_ms,
        )
        await repo.add_retrieval_hits(
            session,
            record.id,
            [(r.chunk_id, r.rank, r.score) for r in results],
        )
        await session.commit()
        query_id = record.id

    return RetrievalResult(
        query=query,
        k=k,
        embedding_model=embedder.model_name,
        latency_ms=latency_ms,
        results=results,
        query_id=query_id,
        warning=warning,
    )


__all__ = ["RetrievalResult", "RetrievedChunk", "retrieve"]
