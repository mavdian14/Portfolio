"""retrieval: the query log, and the vector index

Revision ID: 0002_retrieval
Revises: 0001_initial_schema
Create Date: 2026-12-02

Two things: the tables that make a bad answer diagnosable after the fact, and the index that
makes a search fast enough to be worth diagnosing.

**HNSW rather than IVFFlat.** IVFFlat clusters the vectors into lists at build time and searches
only the nearest few, which means it needs a representative sample before it is any good — on a
corpus of a few hundred rows it is both slower and less accurate than a sequential scan, and it
degrades badly when the data drifts from what it was built on. HNSW builds a navigable graph
incrementally, has no training step, and behaves sensibly from the first row. For a corpus that
grows by re-ingesting documents, that is the whole argument.

`vector_cosine_ops` must match the operator the query uses. The retriever orders by `<=>`
(cosine distance); an index built for `vector_l2_ops` would simply not be used, and the query
would silently fall back to a sequential scan — correct, and slow.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002_retrieval"
down_revision: str | None = "0001_initial_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "queries",
        sa.Column("id", sa.BigInteger(), autoincrement=True, primary_key=True),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("top_k", sa.Integer(), nullable=False),
        # Which embedder answered this query. A query embedded with a different model than the
        # corpus is the failure this column exists to make visible.
        sa.Column("embedding_model", sa.String(length=128), nullable=False),
        sa.Column("result_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("latency_ms", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )

    op.create_table(
        "retrieval_hits",
        sa.Column("id", sa.BigInteger(), autoincrement=True, primary_key=True),
        sa.Column(
            "query_id",
            sa.BigInteger(),
            sa.ForeignKey("queries.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "chunk_id",
            sa.BigInteger(),
            sa.ForeignKey("chunks.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("rank", sa.Integer(), nullable=False),
        sa.Column("score", sa.Float(), nullable=False),
        # Rank is unique per query: two chunks cannot both be the third result. This makes the
        # ordering a fact about the table rather than a convention in the code.
        sa.UniqueConstraint("query_id", "rank", name="uq_retrieval_hits_query_rank"),
    )
    op.create_index("ix_retrieval_hits_query_id", "retrieval_hits", ["query_id"])
    op.create_index("ix_retrieval_hits_chunk_id", "retrieval_hits", ["chunk_id"])

    # `m` is the number of bidirectional links per node and `ef_construction` the size of the
    # candidate list while building. Both are the library defaults, which are well suited to a
    # corpus of this size; they are stated explicitly rather than left implicit so that tuning
    # them later is a visible change rather than a discovery.
    op.execute(
        "CREATE INDEX ix_chunks_embedding_hnsw ON chunks "
        "USING hnsw (embedding vector_cosine_ops) "
        "WITH (m = 16, ef_construction = 64)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_chunks_embedding_hnsw")
    op.drop_index("ix_retrieval_hits_chunk_id", table_name="retrieval_hits")
    op.drop_index("ix_retrieval_hits_query_id", table_name="retrieval_hits")
    op.drop_table("retrieval_hits")
    op.drop_table("queries")
