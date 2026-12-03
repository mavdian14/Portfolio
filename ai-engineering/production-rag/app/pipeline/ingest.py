"""Document ingestion: markdown in, chunks stored.

This module deliberately does not import FastAPI. `evals/run.py` and the corpus ingest script
both drive it directly, and a pipeline that can only be reached over HTTP is a pipeline that
can only be tested over HTTP.
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db import repo
from app.domain.chunking import chunk_markdown


class DocumentTooLargeError(ValueError):
    """The document exceeds `max_document_chars`.

    Raised rather than truncating: a silently shortened document is a document whose later
    sections are missing from the index, which shows up much later as a retrieval miss with no
    obvious cause.
    """


@dataclass(frozen=True)
class IngestOutcome:
    document_id: uuid.UUID
    title: str
    chunks: int
    token_count: int
    duplicate: bool


def content_hash(text: str) -> str:
    """sha256 of the document text, as stored.

    Computed over the text rather than over the chunk list so that changing the chunker does not
    make every document look new. Re-chunking an unchanged document is then an explicit action
    rather than a side effect of a deploy.
    """
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def slugify(title: str) -> str:
    """A filesystem-safe fallback for `source_path`."""
    keep = [c.lower() if c.isalnum() else "-" for c in title]
    slug = "".join(keep).strip("-")
    while "--" in slug:
        slug = slug.replace("--", "-")
    return slug or "document"


async def ingest_document(
    session: AsyncSession,
    *,
    title: str,
    text: str,
    doc_type: str = "guidance",
    source_path: str | None = None,
    source_url: str | None = None,
    publisher: str | None = None,
    licence: str | None = None,
    attribution: str | None = None,
    doc_version: str | None = None,
) -> IngestOutcome:
    """Chunk a document and store it, or return the existing row if it is unchanged."""
    settings = get_settings()
    if len(text) > settings.max_document_chars:
        raise DocumentTooLargeError(
            f"document is {len(text):,} characters; the limit is {settings.max_document_chars:,}"
        )

    digest = content_hash(text)
    existing = await repo.get_document_by_hash(session, digest)
    if existing is not None:
        return IngestOutcome(
            document_id=existing.id,
            title=existing.title,
            chunks=existing.chunk_count,
            token_count=existing.token_count,
            duplicate=True,
        )

    chunks = chunk_markdown(
        text,
        document_title=title,
        max_tokens=settings.chunk_max_tokens,
        overlap_paragraphs=settings.chunk_overlap_paragraphs,
    )
    token_count = sum(chunk.token_count for chunk in chunks)

    document = await repo.create_document(
        session,
        title=title,
        doc_type=doc_type,
        source_path=source_path or f"corpus/{slugify(title)}.md",
        content_hash=digest,
        source_url=source_url,
        publisher=publisher,
        licence=licence,
        attribution=attribution,
        doc_version=doc_version,
        chunk_count=len(chunks),
        token_count=token_count,
    )
    await repo.add_chunks(session, document.id, chunks)
    await session.commit()

    return IngestOutcome(
        document_id=document.id,
        title=document.title,
        chunks=len(chunks),
        token_count=token_count,
        duplicate=False,
    )


def read_markdown(path: Path) -> str:
    return path.read_text(encoding="utf-8")


__all__ = [
    "DocumentTooLargeError",
    "IngestOutcome",
    "content_hash",
    "ingest_document",
    "read_markdown",
    "slugify",
]
