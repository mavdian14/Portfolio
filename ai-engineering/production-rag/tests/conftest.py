"""Shared test fixtures.

Two things here are deliberate:

* The database URL is set **before** `app.config` is imported, because `get_settings` is cached
  and `app.db.session` builds its engine at import time. Setting it later would silently point
  the suite at the development database.
* The schema is built from `Base.metadata`, not by running Alembic. Migrations are verified
  separately and deliberately (`test_migrations.py`), so the suite does not pay the cost of an
  Alembic run on every test session — and a bug in a migration shows up as a migration failure
  rather than as a mysterious fixture error.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator

# Must precede any `app.*` import.
TEST_DATABASE_URL = "postgresql+asyncpg://localhost:5432/production_rag_test"
os.environ["DATABASE_URL"] = TEST_DATABASE_URL
os.environ.setdefault("CHUNK_MAX_TOKENS", "800")

import pytest  # noqa: E402
from httpx import ASGITransport, AsyncClient  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine  # noqa: E402

from app.config import EMBEDDING_DIM  # noqa: E402
from app.db.models import Base  # noqa: E402
from app.db.session import SessionLocal  # noqa: E402
from app.embedding.local import LocalHashEmbedder  # noqa: E402


@pytest.fixture(scope="session")
async def schema() -> AsyncIterator[None]:
    """Create the schema once for the whole session."""
    engine = create_async_engine(TEST_DATABASE_URL)
    async with engine.begin() as connection:
        await connection.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        await connection.run_sync(Base.metadata.drop_all)
        await connection.run_sync(Base.metadata.create_all)
    yield
    await engine.dispose()


@pytest.fixture(autouse=True)
async def clean_tables(schema: None) -> AsyncIterator[None]:
    """Empty the tables after each test.

    After, not before: when a test fails, the rows it created are still there to inspect, which
    is usually faster than re-running it under a debugger.
    """
    yield
    async with SessionLocal() as session:
        # `retrieval_hits` and `queries` are named explicitly rather than left to CASCADE: a
        # cascade from `chunks` would clear the hits but leave the parent `queries` rows behind,
        # and a leaked row there would make a later `count_queries` assertion pass for the wrong
        # reason.
        await session.execute(
            text("TRUNCATE retrieval_hits, queries, chunks, documents RESTART IDENTITY CASCADE")
        )
        await session.commit()


@pytest.fixture
async def client() -> AsyncIterator[AsyncClient]:
    """An HTTP client wired straight to the ASGI app — no server, no port, no sockets."""
    from app.main import app

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as http_client:
        yield http_client


@pytest.fixture
async def session() -> AsyncIterator[AsyncSession]:
    """A database session for tests that drive the pipeline directly."""
    async with SessionLocal() as db_session:
        yield db_session


@pytest.fixture
def embedder() -> LocalHashEmbedder:
    """The deterministic local embedder, so retrieval tests need no key and no network."""
    return LocalHashEmbedder(dim=EMBEDDING_DIM)


#: A small corpus with deliberate lexical overlap, for testing ranking. Two passages about
#: freight authority with different thresholds, and one unrelated passage, so that "did it rank
#: the right one first" has a defensible right answer.
FREIGHT_DOC = (
    "# Expedite and Freight Authority\n"
    "\n"
    "This note sets out who may authorise expedited freight.\n"
    "\n"
    "## 5.3 Authority thresholds\n"
    "Air freight above five thousand pounds requires the Supply Chain Manager's approval. "
    "Below that threshold the category lead may approve expedited freight.\n"
)

STOCK_DOC = (
    "# Stockholding Policy\n"
    "\n"
    "## 2.1 Strategic reserves\n"
    "Strategic reserves of critical components may be held where lead time variability "
    "justifies the holding cost. Stockpiling decisions require a business case.\n"
)

RANSOMWARE_DOC = (
    "# Supply Chain Security\n"
    "\n"
    "## 1.1 Minimum standards\n"
    "Suppliers must demonstrate ransomware prevention and recovery controls, evidenced by "
    "independent audit or external accreditation.\n"
)


@pytest.fixture
async def corpus(session: AsyncSession) -> AsyncIterator[dict[str, str]]:
    """Ingest the three sample documents and embed them with the local embedder.

    Embedded here rather than in each test because every retrieval test needs an index to search,
    and building one per test would triple the suite's runtime for no extra coverage.
    """
    from app.pipeline.embed import embed_pending
    from app.pipeline.ingest import ingest_document

    ids: dict[str, str] = {}
    for key, (title, body) in {
        "freight": ("Expedite and Freight Authority", FREIGHT_DOC),
        "stock": ("Stockholding Policy", STOCK_DOC),
        "security": ("Supply Chain Security", RANSOMWARE_DOC),
    }.items():
        outcome = await ingest_document(
            session, title=title, text=body, source_path=f"corpus/{key}.md"
        )
        ids[key] = str(outcome.document_id)

    await embed_pending(session, LocalHashEmbedder(dim=EMBEDDING_DIM))
    yield ids
