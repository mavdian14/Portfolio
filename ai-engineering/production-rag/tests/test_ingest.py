"""Tests for the ingest pipeline.

The pipeline is driven directly here rather than over HTTP, because `evals/run.py` and
`scripts/ingest_corpus.py` do the same — a pipeline that can only be reached through a route
handler is a pipeline that can only be tested through one.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db import repo
from app.pipeline.ingest import (
    DocumentTooLargeError,
    content_hash,
    ingest_document,
    slugify,
)

CORPUS_DIR = Path(__file__).resolve().parent.parent / "corpus"

_FILLER = (
    "The assessment should be repeated annually and whenever a material change in the "
    "supplier's circumstances becomes known to the contracting authority. "
) * 12

SAMPLE = (
    "# Supplier Financial Health\n"
    "\n"
    "How to assess whether a supplier is likely to remain solvent.\n"
    "\n"
    "## 2.1 Ratios\n"
    "The current ratio is current assets divided by current liabilities.\n"
    "\n"
    f"{_FILLER}\n"
    "\n"
    "## 2.2 Red flags\n"
    "A declining current ratio over three consecutive years warrants escalation.\n"
    "\n"
    f"{_FILLER}\n"
)


async def test_ingest_stores_a_document_and_its_chunks(session: AsyncSession):
    outcome = await ingest_document(
        session, title="Supplier Financial Health", text=SAMPLE, doc_type="guidance"
    )
    assert outcome.duplicate is False
    assert outcome.chunks >= 2
    assert outcome.token_count > 0

    document = await repo.get_document(session, outcome.document_id)
    assert document is not None
    assert document.chunk_count == outcome.chunks
    assert document.content_hash == content_hash(SAMPLE)

    chunks = await repo.get_chunks(session, outcome.document_id)
    assert len(chunks) == outcome.chunks
    assert [c.ordinal for c in chunks] == list(range(len(chunks)))


async def test_re_ingesting_unchanged_text_returns_the_same_document(session: AsyncSession):
    first = await ingest_document(session, title="A", text=SAMPLE)
    second = await ingest_document(session, title="A", text=SAMPLE)
    assert second.duplicate is True
    assert second.document_id == first.document_id
    assert await repo.count_documents(session) == 1


async def test_ingest_defaults_the_source_path_from_the_title(session: AsyncSession):
    outcome = await ingest_document(session, title="Some Policy Note", text=SAMPLE)
    document = await repo.get_document(session, outcome.document_id)
    assert document is not None
    assert document.source_path == "corpus/some-policy-note.md"


async def test_ingest_rejects_a_document_over_the_configured_limit(session: AsyncSession):
    limit = get_settings().max_document_chars
    with pytest.raises(DocumentTooLargeError):
        await ingest_document(session, title="huge", text="x" * (limit + 1))


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Some Policy Note", "some-policy-note"),
        ("  Spaced  Out  ", "spaced-out"),
        ("Already-slugged", "already-slugged"),
        ("!!!", "document"),
    ],
)
def test_slugify(title: str, expected: str):
    assert slugify(title) == expected


# --- against the real corpus ---------------------------------------------------------------


@pytest.mark.parametrize("filename", sorted(p.name for p in CORPUS_DIR.glob("uk-*.md")))
async def test_every_corpus_document_ingests_with_usable_heading_paths(
    session: AsyncSession, filename: str
):
    """The corpus is the reason the chunker exists, so it is also the chunker's real test.

    Every document must ingest, produce chunks that all carry a heading path, and contain no
    empty chunk. A document that ingests but produces one enormous chunk, or chunks with blank
    paths, would pass a naive smoke test and fail in retrieval.
    """
    text = (CORPUS_DIR / filename).read_text(encoding="utf-8")
    outcome = await ingest_document(
        session, title=filename.removesuffix(".md"), text=text, doc_type="guidance"
    )
    assert outcome.chunks > 0, f"{filename} produced no chunks"

    chunks = await repo.get_chunks(session, outcome.document_id)
    assert all(c.heading_path.strip() for c in chunks), f"{filename} has a blank heading path"
    assert all(c.text.strip() for c in chunks), f"{filename} has an empty chunk"
    assert all(c.token_count > 0 for c in chunks)
    # Sanity bound: a chunk the size of a whole report means the splitter gave up.
    assert max(c.token_count for c in chunks) < 5_000, f"{filename} has an implausibly large chunk"


async def test_a_real_document_is_searchable_by_its_own_words(session: AsyncSession):
    """A concrete check that chunk text is the document's text, not a reflowed approximation."""
    path = CORPUS_DIR / "uk-01-supply-chains-resilience-framework.md"
    outcome = await ingest_document(
        session, title="resilience-framework", text=path.read_text(encoding="utf-8")
    )
    chunks = await repo.get_chunks(session, outcome.document_id)
    joined = "\n".join(c.text for c in chunks)
    assert "diversification" in joined
    assert "stockpiling" in joined
