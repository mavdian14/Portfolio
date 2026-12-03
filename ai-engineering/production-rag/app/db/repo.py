"""All SQL for the service.

Route handlers call these functions; they do not build queries. Keeping the queries in one
module means a change to how a document is fetched is a change in one place, and it means the
ingest path and the eval path issue byte-identical queries rather than two subtly different ones.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Chunk, Document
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


__all__ = [
    "add_chunks",
    "count_documents",
    "create_document",
    "delete_document",
    "get_chunks",
    "get_document",
    "get_document_by_hash",
    "list_documents",
]
