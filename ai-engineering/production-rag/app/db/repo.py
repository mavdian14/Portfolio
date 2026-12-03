"""All SQL for the service.

Route handlers call these functions; they do not build queries. Keeping the queries in one
module means a change to how a document is fetched is a change in one place, and it means the
ingest path and the eval path issue byte-identical queries rather than two subtly different ones.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from sqlalchemy import delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from app.db.models import Chunk, Document, Query, RetrievalHit
from app.domain.chunking import Chunk as ChunkData


async def get_document(session: AsyncSession, document_id: uuid.UUID) -> Document | None:
    return await session.get(Document, document_id)


async def get_document_by_hash(session: AsyncSession, content_hash: str) -> Document | None:
    """Look up a document by the hash of its content.

    This is what makes ingestion idempotent: the same text ingested twice returns the existing
    document rather than a second copy competing with it in the index.
    """
    result = await session.execute(select(Document).where(Document.content_hash == content_hash))
    return result.scalar_one_or_none()


async def list_documents(
    session: AsyncSession,
    *,
    doc_type: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> Sequence[Document]:
    statement = select(Document).order_by(Document.ingested_at.desc(), Document.title)
    if doc_type is not None:
        statement = statement.where(Document.doc_type == doc_type)
    result = await session.execute(statement.limit(limit).offset(offset))
    return result.scalars().all()


async def count_documents(session: AsyncSession, *, doc_type: str | None = None) -> int:
    statement = select(func.count()).select_from(Document)
    if doc_type is not None:
        statement = statement.where(Document.doc_type == doc_type)
    result = await session.execute(statement)
    return int(result.scalar_one())


async def create_document(
    session: AsyncSession,
    *,
    title: str,
    doc_type: str,
    source_path: str,
    content_hash: str,
    source_url: str | None = None,
    publisher: str | None = None,
    licence: str | None = None,
    attribution: str | None = None,
    doc_version: str | None = None,
    chunk_count: int = 0,
    token_count: int = 0,
) -> Document:
    document = Document(
        title=title,
        doc_type=doc_type,
        source_path=source_path,
        content_hash=content_hash,
        source_url=source_url,
        publisher=publisher,
        licence=licence,
        attribution=attribution,
        doc_version=doc_version,
        chunk_count=chunk_count,
        token_count=token_count,
    )
    session.add(document)
    await session.flush()
    return document


async def add_chunks(
    session: AsyncSession,
    document_id: uuid.UUID,
    chunks: Sequence[ChunkData],
) -> int:
    """Insert the chunks for a document, preserving the chunker's ordering.

    `ordinal` is taken from the chunker rather than from the enumeration index, so that the
    stored order is the order the chunker produced even if this function is ever handed a
    filtered sequence.
    """
    session.add_all(
        [
            Chunk(
                document_id=document_id,
                ordinal=chunk.ordinal,
                heading_path=chunk.heading_path,
                text=chunk.text,
                token_count=chunk.token_count,
            )
            for chunk in chunks
        ]
    )
    await session.flush()
    return len(chunks)


async def get_chunks(session: AsyncSession, document_id: uuid.UUID) -> Sequence[Chunk]:
    result = await session.execute(
        select(Chunk).where(Chunk.document_id == document_id).order_by(Chunk.ordinal)
    )
    return result.scalars().all()


async def delete_document(session: AsyncSession, document_id: uuid.UUID) -> bool:
    """Delete a document and its chunks. Chunks go with it via `ON DELETE CASCADE`."""
    result = await session.execute(delete(Document).where(Document.id == document_id))
    return bool(result.rowcount)


# --- embedding ------------------------------------------------------------------------------


async def get_chunks_needing_embeddings(
    session: AsyncSession,
    *,
    model_name: str,
    limit: int | None = None,
) -> Sequence[Chunk]:
    """Chunks that are unembedded, or embedded with a different model.

    The second condition is what makes switching embedding models a re-embed rather than a
    silent corruption: changing `EMBEDDING_MODEL` makes every chunk eligible again, so the
    embed script picks the whole corpus up without anyone having to remember to clear it first.
    """
    statement = (
        select(Chunk)
        # `populate_existing` forces the returned objects to be refreshed from the database even
        # when they are already in the session's identity map. Without it, a chunk embedded
        # earlier in the same session would come back still looking unembedded, and the caller
        # would re-embed it — or worse, report that work remained when it did not.
        .execution_options(populate_existing=True)
        .where(or_(Chunk.embedding.is_(None), Chunk.embedding_model != model_name))
        .order_by(Chunk.document_id, Chunk.ordinal)
    )
    if limit is not None:
        statement = statement.limit(limit)
    result = await session.execute(statement)
    return result.scalars().all()


async def count_embeddings_by_model(session: AsyncSession) -> Sequence[tuple[str | None, int]]:
    """How many chunks carry vectors from each model. A mixed result is a problem, not a detail."""
    result = await session.execute(
        select(Chunk.embedding_model, func.count())
        .where(Chunk.embedding.is_not(None))
        .group_by(Chunk.embedding_model)
        .order_by(func.count().desc())
    )
    return [(row[0], int(row[1])) for row in result.all()]


# --- retrieval ------------------------------------------------------------------------------


async def search_chunks(
    session: AsyncSession,
    *,
    embedding: list[float],
    model_name: str,
    k: int,
) -> Sequence[tuple[Chunk, float]]:
    """Nearest chunks by cosine distance, restricted to vectors from `model_name`.

    The model filter is the important part and it is deliberately in the SQL rather than in a
    check above it. Comparing a query against vectors from a different model does not raise — it
    returns plausible neighbours from the wrong region of the space, and the failure presents as
    "the model is bad at answering" rather than "the vectors are incomparable".

    Ordering is by raw distance (`<=>`) rather than by the derived score, because that is the
    form the HNSW index can serve. Scoring in the ORDER BY would defeat the index and quietly
    turn every search into a sequential scan.
    """
    distance = Chunk.embedding.cosine_distance(embedding)
    statement = (
        select(Chunk, (1.0 - distance).label("score"))
        # The document is loaded eagerly, in the same query. Reading `chunk.document` lazily
        # would be a second query per result, issued from inside the result-building loop where
        # there is no await — which in async SQLAlchemy is a `MissingGreenlet`, not a slow query.
        .options(joinedload(Chunk.document))
        .where(Chunk.embedding.is_not(None))
        .where(Chunk.embedding_model == model_name)
        .order_by(distance)
        .limit(k)
    )
    result = await session.execute(statement)
    return [(row[0], float(row[1])) for row in result.all()]


async def create_query(
    session: AsyncSession,
    *,
    text: str,
    top_k: int,
    embedding_model: str,
    result_count: int,
    latency_ms: int,
) -> Query:
    query = Query(
        text=text,
        top_k=top_k,
        embedding_model=embedding_model,
        result_count=result_count,
        latency_ms=latency_ms,
    )
    session.add(query)
    await session.flush()
    return query


async def add_retrieval_hits(
    session: AsyncSession,
    query_id: int,
    hits: Sequence[tuple[int, int, float]],
) -> int:
    """Record `(chunk_id, rank, score)` triples for one query."""
    if not hits:
        return 0
    session.add_all(
        [
            RetrievalHit(query_id=query_id, chunk_id=chunk_id, rank=rank, score=score)
            for chunk_id, rank, score in hits
        ]
    )
    await session.flush()
    return len(hits)


async def get_query(session: AsyncSession, query_id: int) -> Query | None:
    return await session.get(Query, query_id)


async def get_retrieval_hits(session: AsyncSession, query_id: int) -> Sequence[RetrievalHit]:
    result = await session.execute(
        select(RetrievalHit).where(RetrievalHit.query_id == query_id).order_by(RetrievalHit.rank)
    )
    return result.scalars().all()


async def count_queries(session: AsyncSession) -> int:
    result = await session.execute(select(func.count()).select_from(Query))
    return int(result.scalar_one())


__all__ = [
    "add_chunks",
    "add_retrieval_hits",
    "count_documents",
    "count_embeddings_by_model",
    "count_queries",
    "create_document",
    "create_query",
    "delete_document",
    "get_chunks",
    "get_chunks_needing_embeddings",
    "get_document",
    "get_document_by_hash",
    "get_query",
    "get_retrieval_hits",
    "list_documents",
    "search_chunks",
]
