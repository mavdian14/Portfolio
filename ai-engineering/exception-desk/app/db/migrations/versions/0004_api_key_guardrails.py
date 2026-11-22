"""demo-key guardrails

Two tables, and the reasoning is worth stating because the alternative is cheaper.

A public demo with a live provider is somebody else's bill waiting to happen. The plan named
this as the one pitfall that costs real money, so the guardrails land before the deploy rather
than after the first invoice.

* ``api_keys`` — who may call. Stores a sha256 **hash**, never the key. A key that can be read
  back out of the database leaks with the database, and verification is a hash comparison
  anyway, so there is nothing to gain by keeping the plaintext.
* ``api_key_usage`` — how often, per key, per fixed one-minute window.

Why a table rather than an in-process counter: the API scales by adding processes, and a
process-local limiter multiplies the effective limit by the number of processes. The counter
has to live where all of them can see it, and that is the database this service already has.

The **token** budget is deliberately global rather than per-key (see ``DAILY_TOKEN_CAP``). The
thing being bounded is the bill, and the bill does not care which key spent it.

Revision ID: 0004_api_key_guardrails
Revises: 0003_decision_execution
Create Date: 2026-11-22
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004_api_key_guardrails"
down_revision: str | None = "0003_decision_execution"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "api_keys",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("key_hash", sa.Text(), nullable=False),
        sa.Column("label", sa.Text(), nullable=False),
        sa.Column(
            "requests_per_minute", sa.Integer(), server_default="30", nullable=False
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("key_hash"),
    )

    op.create_table(
        "api_key_usage",
        sa.Column("api_key_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("window_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("request_count", sa.Integer(), server_default="0", nullable=False),
        sa.ForeignKeyConstraint(["api_key_id"], ["api_keys.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("api_key_id", "window_start"),
    )


def downgrade() -> None:
    op.drop_table("api_key_usage")
    op.drop_table("api_keys")
