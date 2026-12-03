"""Request and response schemas.

Kept separate from the SQLAlchemy models so that the wire format is a deliberate decision rather
than whatever the tables happen to look like. Notably `content_hash` and the licence fields are
exposed: for a corpus redistributed in a public repository, a citation should be able to say
where its source came from and under what terms.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class DocumentCreate(BaseModel):
    """A document to ingest.

    `text` is markdown. The chunker parses heading structure, so text converted from HTML with
    its headings flattened would ingest successfully and retrieve badly — see `corpus/fetch.py`
    for the conversion that preserves them.
    """

    title: str = Field(min_length=1, max_length=500)
    text: str = Field(min_length=1)
    doc_type: str = Field(default="guidance", max_length=64)
    source_path: str | None = Field(default=None, max_length=1000)
    source_url: str | None = Field(default=None, max_length=2000)
    publisher: str | None = Field(default=None, max_length=128)
    licence: str | None = None
    attribution: str | None = None
    doc_version: str | None = Field(default=None, max_length=64)


class ChunkOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    ordinal: int
    heading_path: str
    text: str
    token_count: int
    #: Null until week 2 embeds it. Surfaced so that "is this corpus embedded, and with which
    #: model?" is answerable from the API rather than only from the database.
    embedding_model: str | None = None


class DocumentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str
    doc_type: str
    source_path: str
    source_url: str | None
    publisher: str | None
    licence: str | None
    attribution: str | None
    doc_version: str | None
    content_hash: str
    chunk_count: int
    token_count: int
    ingested_at: datetime


class DocumentDetail(DocumentOut):
    chunks: list[ChunkOut]


class DocumentListOut(BaseModel):
    total: int
    limit: int
    offset: int
    items: list[DocumentOut]


class IngestResult(BaseModel):
    """The outcome of an ingest request.

    `duplicate` is not an error. Ingestion is idempotent on content hash, so re-ingesting the
    same text returns the existing document — which is what makes the ingest script safe to run
    repeatedly against a corpus that has not changed.
    """

    document_id: uuid.UUID
    title: str
    chunks: int
    token_count: int
    duplicate: bool


__all__ = [
    "ChunkOut",
    "DocumentCreate",
    "DocumentDetail",
    "DocumentListOut",
    "DocumentOut",
    "IngestResult",
]
