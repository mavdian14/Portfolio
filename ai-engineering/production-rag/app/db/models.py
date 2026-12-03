"""SQLAlchemy models.

Two tables, and `chunks` is the one that matters: it is the unit of retrieval, of citation and
of evaluation, so most of the design decisions in this project show up as columns on it.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import UUID as PgUUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from app.config import EMBEDDING_DIM


class Base(DeclarativeBase):
    pass


class Document(Base):
    """A source document, as ingested.

    Provenance is stored on the row rather than kept in a side file, because this corpus is
    redistributed in a public repository and a citation should be able to say where its source
    came from and under what terms — not just for the one document, but for the passage the
    answer actually used.
    """

    __tablename__ = "documents"

    id: Mapped[uuid.UUID] = mapped_column(
        PgUUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    title: Mapped[str] = mapped_column(Text, nullable=False)
    doc_type: Mapped[str] = mapped_column(String(64), nullable=False, default="guidance")
    source_path: Mapped[str] = mapped_column(Text, nullable=False)
    source_url: Mapped[str | None] = mapped_column(Text)
    publisher: Mapped[str | None] = mapped_column(String(128))
    licence: Mapped[str | None] = mapped_column(Text)
    attribution: Mapped[str | None] = mapped_column(Text)
    doc_version: Mapped[str | None] = mapped_column(String(64))
    effective_date: Mapped[date | None] = mapped_column(Date)

    #: sha256 of the markdown. Unique, which is what makes re-ingesting a no-op rather than a
    #: second copy of the same document.
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)

    chunk_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    token_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    ingested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    chunks: Mapped[list[Chunk]] = relationship(
        back_populates="document",
        cascade="all, delete-orphan",
        order_by="Chunk.ordinal",
    )

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<Document {self.source_path!r} chunks={self.chunk_count}>"


class Chunk(Base):
    """One retrievable, citable unit of a document."""

    __tablename__ = "chunks"
    __table_args__ = (
        # Ordinals are assigned by the chunker and must be unique per document, so a partial
        # re-ingest that got the ordering wrong fails loudly instead of interleaving silently.
        UniqueConstraint("document_id", "ordinal", name="uq_chunks_document_ordinal"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    document_id: Mapped[uuid.UUID] = mapped_column(
        PgUUID(as_uuid=True),
        ForeignKey("documents.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    #: Every heading above this chunk, joined with " > ". This is what makes a citation
    #: checkable: "5. Expedite and Freight > 5.3 Authority thresholds".
    heading_path: Mapped[str] = mapped_column(Text, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    token_count: Mapped[int] = mapped_column(Integer, nullable=False)

    #: Null until embedded. The column exists from the first migration so that week 2 adds an
    #: index rather than altering a populated table.
    embedding: Mapped[list[float] | None] = mapped_column(Vector(EMBEDDING_DIM))
    #: Which model produced `embedding`. Swap the model and every stored vector silently becomes
    #: meaningless — queries still return *something*, just the wrong things. Recording it here
    #: turns that into a `WHERE embedding_model <> $1` instead of a mystery.
    embedding_model: Mapped[str | None] = mapped_column(String(128))

    document: Mapped[Document] = relationship(back_populates="chunks")

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<Chunk {self.id} ordinal={self.ordinal} path={self.heading_path[:40]!r}>"


class Query(Base):
    """One search request, and what it cost.

    A log, not a cache. The first question about a retrieval service that returned something
    useless is "what did it actually return, and in what order?" — and by then the request is
    long gone. Recording it makes that answerable after the fact rather than only during a live
    debug, which is the same argument as Month 1's evidence table.
    """

    __tablename__ = "queries"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    top_k: Mapped[int] = mapped_column(Integer, nullable=False)
    #: Which embedder answered this query. A query embedded with a different model than the
    #: corpus is the failure this column exists to make visible.
    embedding_model: Mapped[str] = mapped_column(String(128), nullable=False)
    result_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    #: Time in the retrieval itself — embedding the query plus the vector search. Excludes the
    #: request's own overhead, so it is comparable across runs.
    latency_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    hits: Mapped[list[RetrievalHit]] = relationship(
        back_populates="query", cascade="all, delete-orphan", order_by="RetrievalHit.rank"
    )

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<Query {self.id} k={self.top_k} results={self.result_count}>"


class RetrievalHit(Base):
    """One chunk returned by one query, at one rank."""

    __tablename__ = "retrieval_hits"
    __table_args__ = (
        # Rank is unique per query: two chunks cannot both be the third result. This is what
        # makes the ordering a fact about the table rather than a convention in the code.
        UniqueConstraint("query_id", "rank", name="uq_retrieval_hits_query_rank"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    query_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("queries.id", ondelete="CASCADE"), nullable=False, index=True
    )
    chunk_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("chunks.id", ondelete="CASCADE"), nullable=False, index=True
    )
    rank: Mapped[int] = mapped_column(Integer, nullable=False)
    #: Cosine similarity, so higher is better. Stored as a float rather than the raw distance
    #: because "how good was this match?" is the question being asked of it.
    score: Mapped[float] = mapped_column(Float, nullable=False)

    query: Mapped[Query] = relationship(back_populates="hits")
    chunk: Mapped[Chunk] = relationship()

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<RetrievalHit query={self.query_id} rank={self.rank} score={self.score:.3f}>"


__all__ = ["Base", "Chunk", "Document", "Query", "RetrievalHit"]
