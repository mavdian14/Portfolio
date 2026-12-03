"""The migrations must apply and reverse from an empty database.

A migration that only ever runs forwards is a migration nobody has tested. This suite builds a
scratch database from nothing, applies every revision, reverses every revision, and checks that
nothing was left behind — which is what catches a `downgrade` that drops a table but forgets an
index, or a revision whose `down_revision` points at the wrong parent.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import psycopg
import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
MIGRATION_DB = "production_rag_migration_test"
ADMIN_DSN = "postgresql://localhost/postgres"
MIGRATION_DSN = f"postgresql://localhost/{MIGRATION_DB}"


def _run_alembic(*args: str) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "DATABASE_URL": f"postgresql+asyncpg://localhost:5432/{MIGRATION_DB}",
    }
    return subprocess.run(
        [str(PROJECT_ROOT / ".venv" / "bin" / "alembic"), *args],
        cwd=PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )


def _tables() -> set[str]:
    with psycopg.connect(MIGRATION_DSN, autocommit=True) as connection:
        rows = connection.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
        ).fetchall()
    return {row[0] for row in rows}


@pytest.fixture(scope="module")
def scratch_database():
    with psycopg.connect(ADMIN_DSN, autocommit=True) as connection:
        connection.execute(f'DROP DATABASE IF EXISTS "{MIGRATION_DB}" WITH (FORCE)')
        connection.execute(f'CREATE DATABASE "{MIGRATION_DB}"')
    yield MIGRATION_DB
    with psycopg.connect(ADMIN_DSN, autocommit=True) as connection:
        connection.execute(f'DROP DATABASE IF EXISTS "{MIGRATION_DB}" WITH (FORCE)')


def test_upgrade_creates_the_expected_schema(scratch_database: str):
    result = _run_alembic("upgrade", "head")
    assert result.returncode == 0, result.stderr

    tables = _tables()
    assert {"alembic_version", "documents", "chunks", "queries", "retrieval_hits"} <= tables


def test_the_vector_extension_is_installed_and_the_column_is_a_vector(scratch_database: str):
    """The extension has to be created by the migration, not assumed: a fresh database has no
    `vector` type, and a `CREATE TABLE` referencing it would fail without the extension."""
    with psycopg.connect(MIGRATION_DSN, autocommit=True) as connection:
        extension = connection.execute(
            "SELECT extversion FROM pg_extension WHERE extname = 'vector'"
        ).fetchone()
        column = connection.execute(
            "SELECT udt_name FROM information_schema.columns "
            "WHERE table_name = 'chunks' AND column_name = 'embedding'"
        ).fetchone()
    assert extension is not None, "the vector extension was not created"
    assert column is not None and column[0] == "vector"


def test_the_content_hash_uniqueness_constraint_exists(scratch_database: str):
    """Ingestion's idempotence depends on this constraint existing in the database, not only on
    the application checking first."""
    with psycopg.connect(MIGRATION_DSN, autocommit=True) as connection:
        constraints = connection.execute(
            "SELECT conname FROM pg_constraint WHERE conrelid = 'documents'::regclass"
        ).fetchall()
    names = {row[0] for row in constraints}
    assert "uq_documents_content_hash" in names


def test_the_hnsw_index_is_created_with_the_matching_operator_class(scratch_database: str):
    """The index is raw DDL rather than something `create_all` would produce, so nothing else in
    the suite would notice if it went missing — and a missing index does not fail, it just makes
    every search a sequential scan.

    The operator class matters as much as the index: the retriever orders by `<=>` (cosine), and
    an index built for `vector_l2_ops` would simply not be used. Correct results, silent
    full-table scan, no error anywhere.
    """
    with psycopg.connect(MIGRATION_DSN, autocommit=True) as connection:
        definition = connection.execute(
            "SELECT indexdef FROM pg_indexes "
            "WHERE tablename = 'chunks' AND indexname = 'ix_chunks_embedding_hnsw'"
        ).fetchone()
    assert definition is not None, "the HNSW index was not created"
    assert "hnsw" in definition[0]
    assert "vector_cosine_ops" in definition[0]


def test_the_retrieval_tables_exist(scratch_database: str):
    with psycopg.connect(MIGRATION_DSN, autocommit=True) as connection:
        tables = connection.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
        ).fetchall()
    assert {"queries", "retrieval_hits"} <= {row[0] for row in tables}


def test_downgrade_leaves_nothing_behind(scratch_database: str):
    """Down to base and back: only Alembic's own bookkeeping table should remain."""
    result = _run_alembic("downgrade", "base")
    assert result.returncode == 0, result.stderr
    assert _tables() == {"alembic_version"}


def test_the_schema_is_upgradeable_again_after_a_full_downgrade(scratch_database: str):
    """A downgrade that leaves a stray index or type makes the next upgrade fail, which is
    exactly the situation a rollback in production creates."""
    result = _run_alembic("upgrade", "head")
    assert result.returncode == 0, result.stderr
    assert {"documents", "chunks"} <= _tables()
