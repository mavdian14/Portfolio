"""Tests for the document API.

These exercise the endpoints over ASGI rather than through the pipeline, so the request schema,
the status codes and the response shape are all covered — the pipeline's own behaviour is tested
directly in `test_ingest.py`.
"""

from __future__ import annotations

import uuid

from httpx import AsyncClient

from app.pipeline.ingest import content_hash

#: Padding that pushes each section past the aggregation budget, so the sample exercises
#: splitting and heading paths rather than collapsing into one chunk. A short sample would be
#: aggregated into a single chunk by design, which tests nothing about paths.
_FILLER = (
    "Expedited freight must be approved in writing, recorded against the purchase order, "
    "and reconciled against the freight accrual at month end. "
) * 12

SAMPLE = (
    "# Expedite and Freight Authority\n"
    "\n"
    "This note sets out who may authorise expedited freight.\n"
    "\n"
    "## 5.1 Scope\n"
    "It applies to all critical and important contracts.\n"
    "\n"
    f"{_FILLER}\n"
    "\n"
    "## 5.3 Authority thresholds\n"
    "Air freight above $5,000 requires the Supply Chain Manager's approval. "
    "Below that threshold the category lead may approve.\n"
    "\n"
    f"{_FILLER}\n"
)


async def _ingest(client: AsyncClient, **overrides) -> dict:
    payload = {
        "title": "Expedite and Freight Authority",
        "text": SAMPLE,
        "doc_type": "guidance",
        "source_path": "corpus/05-expedite-and-freight.md",
        "source_url": "https://example.gov.uk/expedite",
        "publisher": "gov.uk",
        "licence": "Open Government Licence v3.0",
        "attribution": "Contains public sector information licensed under the OGL v3.0.",
    }
    payload.update(overrides)
    response = await client.post("/documents", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


# --- ops ----------------------------------------------------------------------------------


async def test_healthz_does_not_touch_the_database(client: AsyncClient):
    response = await client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_readyz_reports_what_is_in_the_index(client: AsyncClient):
    await _ingest(client)
    response = await client.get("/readyz")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["corpus"]["documents"] == 1
    assert body["corpus"]["chunks"] > 0
    # Nothing is embedded until week 2, and the endpoint says so rather than implying otherwise.
    assert body["corpus"]["embedded_chunks"] == 0


# --- ingest -------------------------------------------------------------------------------


async def test_ingest_returns_the_chunk_count(client: AsyncClient):
    body = await _ingest(client)
    assert body["duplicate"] is False
    assert body["chunks"] >= 2
    assert body["token_count"] > 0
    uuid.UUID(body["document_id"])  # parses


async def test_ingesting_the_same_text_twice_is_a_no_op(client: AsyncClient):
    first = await _ingest(client)
    second = await _ingest(client)
    assert second["duplicate"] is True
    assert second["document_id"] == first["document_id"]

    listing = await client.get("/documents")
    assert listing.json()["total"] == 1


async def test_the_content_hash_is_what_makes_ingestion_idempotent(client: AsyncClient):
    """Changing the title but not the text is still the same document — the hash is over the
    text, so re-chunking is an explicit action rather than a side effect of a rename."""
    first = await _ingest(client)
    second = await _ingest(client, title="A Different Title")
    assert second["duplicate"] is True
    assert second["document_id"] == first["document_id"]


async def test_ingest_stores_the_licence_and_attribution(client: AsyncClient):
    body = await _ingest(client)
    detail = await client.get(f"/documents/{body['document_id']}")
    assert detail.json()["licence"] == "Open Government Licence v3.0"
    assert "OGL" in detail.json()["attribution"]


async def test_ingest_rejects_an_empty_document(client: AsyncClient):
    response = await client.post("/documents", json={"title": "x", "text": ""})
    assert response.status_code == 422


async def test_ingest_rejects_a_document_over_the_size_limit(client: AsyncClient):
    response = await client.post("/documents", json={"title": "huge", "text": "x" * 2_000_001})
    assert response.status_code == 413


# --- listing ------------------------------------------------------------------------------


async def test_listing_reports_a_total_independent_of_the_page(client: AsyncClient):
    await _ingest(client)
    await _ingest(client, text=SAMPLE + "\n\nAn extra paragraph to change the hash.\n")
    response = await client.get("/documents", params={"limit": 1})
    body = response.json()
    assert body["total"] == 2
    assert len(body["items"]) == 1
    assert body["limit"] == 1


async def test_listing_filters_by_doc_type(client: AsyncClient):
    await _ingest(client, doc_type="guidance")
    await _ingest(client, doc_type="report", text=SAMPLE + "\n\nDifferent.\n")
    response = await client.get("/documents", params={"doc_type": "report"})
    body = response.json()
    assert body["total"] == 1
    assert body["items"][0]["doc_type"] == "report"


# --- detail -------------------------------------------------------------------------------


async def test_detail_returns_chunks_in_order_with_their_heading_paths(client: AsyncClient):
    body = await _ingest(client)
    detail = (await client.get(f"/documents/{body['document_id']}")).json()
    assert detail["chunks"], "expected at least one chunk"
    assert [c["ordinal"] for c in detail["chunks"]] == list(range(len(detail["chunks"])))
    paths = [c["heading_path"] for c in detail["chunks"]]
    assert any("5.3 Authority thresholds" in p for p in paths)
    # The chunk a citation would point at must contain the text the citation claims.
    threshold_chunk = next(c for c in detail["chunks"] if "5.3" in c["heading_path"])
    assert "$5,000" in threshold_chunk["text"]


async def test_detail_reports_chunks_as_not_yet_embedded(client: AsyncClient):
    body = await _ingest(client)
    detail = (await client.get(f"/documents/{body['document_id']}")).json()
    assert all(c["embedding_model"] is None for c in detail["chunks"])


async def test_unknown_document_is_a_404(client: AsyncClient):
    response = await client.get(f"/documents/{uuid.uuid4()}")
    assert response.status_code == 404


async def test_a_malformed_id_is_a_422(client: AsyncClient):
    assert (await client.get("/documents/not-a-uuid")).status_code == 422


# --- delete -------------------------------------------------------------------------------


async def test_delete_removes_the_document_and_then_it_is_gone(client: AsyncClient):
    body = await _ingest(client)
    assert (await client.delete(f"/documents/{body['document_id']}")).status_code == 204
    assert (await client.get(f"/documents/{body['document_id']}")).status_code == 404
    assert (await client.get("/documents")).json()["total"] == 0


async def test_delete_cascades_to_chunks(client: AsyncClient):
    """The chunks must go with the document. An orphaned chunk is retrievable but unquotable."""
    body = await _ingest(client)
    await client.delete(f"/documents/{body['document_id']}")
    ready = (await client.get("/readyz")).json()
    assert ready["corpus"]["chunks"] == 0


async def test_deleting_twice_is_a_404_the_second_time(client: AsyncClient):
    body = await _ingest(client)
    await client.delete(f"/documents/{body['document_id']}")
    assert (await client.delete(f"/documents/{body['document_id']}")).status_code == 404


# --- pipeline helpers ---------------------------------------------------------------------


def test_content_hash_is_stable_and_hex():
    digest = content_hash(SAMPLE)
    assert digest == content_hash(SAMPLE)
    assert len(digest) == 64
    assert digest != content_hash(SAMPLE + " ")
