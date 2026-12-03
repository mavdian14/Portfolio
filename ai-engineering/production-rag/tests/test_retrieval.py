"""Tests for retrieval: the search endpoint and the pipeline beneath it.

The ranking assertions are lexical on purpose. The local embedder is a lexical model (see
`app/embedding/local.py`), so a query sharing vocabulary with a passage *should* rank it first —
and a test asserting that is a test of the pipeline, not a claim about semantic search.
"""

from __future__ import annotations

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import repo
from app.embedding.local import LocalHashEmbedder
from app.pipeline.retrieve import retrieve

DIM = 768


class _OtherModel(LocalHashEmbedder):
    """The same embedder wearing a different name.

    Used to simulate the situation this whole design guards against: vectors in the index that
    were produced by something other than the configured model. They are valid arrays, they are
    the right width, and comparing against them does not raise.
    """

    def __init__(self, dim: int = DIM) -> None:
        super().__init__(dim=dim)
        self.model_name = f"some-other-model-{dim}"


# --- the pipeline directly ------------------------------------------------------------------


async def test_retrieve_returns_ranked_chunks(session: AsyncSession, corpus: dict[str, str]):
    result = await retrieve(
        session,
        query="who can authorise expedited freight above the threshold",
        k=3,
        embedder=LocalHashEmbedder(dim=DIM),
    )
    assert result.results
    assert [r.rank for r in result.results] == list(range(1, len(result.results) + 1))
    scores = [r.score for r in result.results]
    assert scores == sorted(scores, reverse=True), "results must be ordered by descending score"


async def test_the_lexically_matching_passage_ranks_first(
    session: AsyncSession, corpus: dict[str, str]
):
    result = await retrieve(
        session,
        query="authorise expedited freight approval threshold",
        k=3,
        embedder=LocalHashEmbedder(dim=DIM),
    )
    top = result.results[0]
    assert top.document_title == "Expedite and Freight Authority"
    # The sample document is small enough that its whole subtree aggregates into one chunk, so
    # the path is the document root. What matters is that the right *passage* came first.
    assert "five thousand pounds" in top.text
    assert "Supply Chain Manager" in top.text


async def test_results_carry_their_provenance(session: AsyncSession, corpus: dict[str, str]):
    """A citation has to be able to state where its evidence came from and under what terms,
    without a second query."""
    result = await retrieve(
        session, query="strategic reserves stockpiling", k=1, embedder=LocalHashEmbedder(dim=DIM)
    )
    hit = result.results[0]
    assert hit.document_id is not None
    assert hit.heading_path
    assert hit.text
    assert hit.token_count > 0


async def test_retrieve_logs_the_query_and_its_hits(session: AsyncSession, corpus: dict[str, str]):
    result = await retrieve(
        session, query="ransomware prevention controls", k=2, embedder=LocalHashEmbedder(dim=DIM)
    )
    assert result.query_id is not None

    record = await repo.get_query(session, result.query_id)
    assert record is not None
    assert record.text == "ransomware prevention controls"
    assert record.top_k == 2
    assert record.result_count == len(result.results)

    hits = await repo.get_retrieval_hits(session, result.query_id)
    assert [h.rank for h in hits] == [r.rank for r in result.results]
    assert [h.chunk_id for h in hits] == [r.chunk_id for r in result.results]


async def test_retrieve_can_skip_logging(session: AsyncSession, corpus: dict[str, str]):
    before = await repo.count_queries(session)
    result = await retrieve(
        session, query="freight", k=1, embedder=LocalHashEmbedder(dim=DIM), log=False
    )
    assert result.query_id is None
    assert await repo.count_queries(session) == before


async def test_an_empty_index_is_reported_as_such(session: AsyncSession):
    """The distinction this exists for: "nothing matched" and "nothing could have matched" look
    identical from outside and are not the same problem."""
    result = await retrieve(
        session, query="anything at all", k=3, embedder=LocalHashEmbedder(dim=DIM)
    )
    assert result.results == []
    assert result.warning is not None
    assert "not embedded" in result.warning


async def test_vectors_from_another_model_are_reported_not_silently_compared(
    session: AsyncSession, corpus: dict[str, str]
):
    """The failure mode this project is built to make visible. Nothing errors: the arrays are
    the right width and comparing them returns plausible neighbours from the wrong place."""
    result = await retrieve(session, query="expedited freight", k=3, embedder=_OtherModel())
    assert result.results == [], "vectors from another model must not be compared"
    assert result.warning is not None
    assert "local-hash-v1" in result.warning, "the warning must name what the index actually holds"


# --- the endpoint ----------------------------------------------------------------------------


async def test_search_endpoint_returns_ranked_results(client: AsyncClient, corpus: dict[str, str]):
    response = await client.post("/search", json={"query": "who can authorise air freight", "k": 2})
    assert response.status_code == 200
    body = response.json()
    assert body["k"] == 2
    assert body["result_count"] == len(body["results"]) <= 2
    assert body["query_id"] is not None
    assert body["latency_ms"] >= 0
    assert body["embedding_model"] == "local-hash-v1-768"
    assert body["warning"] is None
    for hit in body["results"]:
        assert hit["heading_path"]
        assert hit["document_title"]


async def test_search_uses_the_default_k_when_unspecified(
    client: AsyncClient, corpus: dict[str, str]
):
    from app.config import get_settings

    response = await client.post("/search", json={"query": "freight"})
    assert response.status_code == 200
    assert response.json()["k"] == get_settings().search_default_k


async def test_search_clamps_k_to_the_server_ceiling(client: AsyncClient, corpus: dict[str, str]):
    """An unbounded `k` is a denial-of-service vector dressed as a feature request."""
    from app.config import get_settings

    response = await client.post("/search", json={"query": "freight", "k": 100_000})
    assert response.status_code == 200
    assert response.json()["k"] == get_settings().search_max_k


async def test_search_rejects_an_empty_query(client: AsyncClient):
    assert (await client.post("/search", json={"query": ""})).status_code == 422


async def test_search_rejects_k_below_one(client: AsyncClient):
    assert (await client.post("/search", json={"query": "x", "k": 0})).status_code == 422


async def test_search_on_an_empty_corpus_warns_rather_than_404s(client: AsyncClient):
    response = await client.post("/search", json={"query": "anything"})
    assert response.status_code == 200
    body = response.json()
    assert body["results"] == []
    assert body["warning"] is not None


async def test_readyz_reports_embedding_progress(client: AsyncClient, corpus: dict[str, str]):
    ready = (await client.get("/readyz")).json()
    assert ready["corpus"]["chunks"] > 0
    assert ready["corpus"]["embedded_chunks"] == ready["corpus"]["chunks"]
    assert ready["corpus"]["stale_embeddings"] == 0
    assert ready["embedding"]["model"] == "local-hash-v1-768"


async def test_readyz_counts_stale_embeddings_after_a_model_change(
    client: AsyncClient, corpus: dict[str, str]
):
    """The only warning available for a silent corruption: a non-zero count here means the index
    holds vectors the current model did not produce.

    Uses FastAPI's `dependency_overrides` rather than patching the module attribute — `Depends`
    captured the function object at import time, so rebinding `deps.get_embedder` afterwards
    would change nothing and the test would pass for the wrong reason.
    """
    from app.api.deps import get_embedder
    from app.main import app

    app.dependency_overrides[get_embedder] = _OtherModel
    try:
        ready = (await client.get("/readyz")).json()
    finally:
        app.dependency_overrides.pop(get_embedder, None)

    assert ready["embedding"]["model"] == f"some-other-model-{DIM}"
    assert ready["corpus"]["stale_embeddings"] > 0
    assert ready["corpus"]["stale_embeddings"] == ready["corpus"]["embedded_chunks"]
    assert ready["corpus"]["embedded_with_current_model"] == 0
