"""Embedding: chunk text in, vectors stored.

This module decides **what text gets embedded**, which is a separate question from what text is
stored. The chunker deliberately keeps the heading path out of `text` so that this decision can
change without re-chunking the corpus; this is that decision, made.

**The heading path is prepended.** A chunk embedded as bare prose loses its subject when it is
short. The uk-05 corpus contains a 25-token clause reading "Incorporates an organisation's net
pension deficit/surplus into Metric 3" — as an isolated embedding that is close to noise, and as
`5. APPENDIX I: Standard Financial Ratios > Metric 4 - Net Debt + Net Pension Deficit/Surplus to
EBITDA Ratio\n\nIncorporates an organisation's net pension deficit/surplus into Metric 3` it is
about the right thing. On a corpus where a fifth of the chunks are short leaf sections under deep
paths, this is not a refinement.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.db import repo
from app.db.models import Chunk
from app.embedding.base import BaseEmbedder

logger = logging.getLogger(__name__)

#: The separator between the heading path and the chunk text. A blank line, so a model that
#: treats the input as prose sees a paragraph break rather than a run-on sentence.
CONTEXT_SEPARATOR = "\n\n"


def embedding_text(chunk: Chunk) -> str:
    """The text actually sent to the embedder for a chunk.

    Stored text stays exactly what the document said; this is the view used for retrieval. Keeping
    them separate is what allows the header strategy to change — or be dropped — without
    re-chunking, and it keeps a citation's quoted text a faithful substring of the source.
    """
    return f"{chunk.heading_path}{CONTEXT_SEPARATOR}{chunk.text}"


@dataclass(frozen=True)
class EmbedOutcome:
    embedded: int
    batches: int
    model_name: str


async def embed_pending(
    session: AsyncSession,
    embedder: BaseEmbedder,
    *,
    limit: int | None = None,
    commit_every_batch: bool = True,
) -> EmbedOutcome:
    """Embed every chunk that has no vector, or whose vector came from another model.

    Committing per batch rather than at the end is deliberate: embedding 450 chunks against a
    hosted API takes long enough that a failure at chunk 400 should not discard 399 chunks of
    paid work. Re-running is cheap because `get_chunks_needing_embeddings` skips what is done.
    """
    chunks = await repo.get_chunks_needing_embeddings(
        session, model_name=embedder.model_name, limit=limit
    )
    if not chunks:
        return EmbedOutcome(embedded=0, batches=0, model_name=embedder.model_name)

    batch_size = getattr(embedder, "_batch_size", 64)
    embedded = batches = 0

    for start in range(0, len(chunks), batch_size):
        batch = list(chunks[start : start + batch_size])
        vectors = await embedder.embed_documents([embedding_text(c) for c in batch])

        # Assigned onto the ORM objects the query already returned, rather than issued as a bulk
        # UPDATE. SQLAlchemy 2.x refuses a bulk update carrying extra WHERE criteria unless the
        # session synchronisation is disabled — and disabling it would leave these objects in the
        # identity map still looking unembedded, so a later read in the same session would see
        # stale state and redo work. Setting the attributes keeps the identity map truthful.
        for chunk, vector in zip(batch, vectors, strict=True):
            chunk.embedding = vector
            chunk.embedding_model = embedder.model_name
        embedded += len(batch)
        batches += 1
        if commit_every_batch:
            await session.commit()
        logger.info("embedded %d/%d chunks with %s", embedded, len(chunks), embedder.model_name)

    if not commit_every_batch:
        await session.commit()

    return EmbedOutcome(embedded=embedded, batches=batches, model_name=embedder.model_name)


async def chunks_missing_embeddings(
    session: AsyncSession, embedder: BaseEmbedder
) -> Sequence[Chunk]:
    """What is left to do, without doing it. Used by the readiness check and the CLI."""
    return await repo.get_chunks_needing_embeddings(session, model_name=embedder.model_name)


__all__ = [
    "CONTEXT_SEPARATOR",
    "EmbedOutcome",
    "chunks_missing_embeddings",
    "embed_pending",
    "embedding_text",
]
