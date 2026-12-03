"""Search endpoint.

Pure retrieval — no generation. That separation is deliberate: this is the layer whose quality
is measured, and mixing a model call into it would make the measurement an end-to-end one that
cannot say whether a bad answer came from the retrieval or from the writing.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_embedder
from app.config import get_settings
from app.db.session import get_session
from app.domain.models import SearchHit, SearchRequest, SearchResponse
from app.embedding.base import BaseEmbedder
from app.pipeline.retrieve import retrieve

router = APIRouter(tags=["search"])


@router.post("/search", response_model=SearchResponse)
async def search(
    payload: SearchRequest,
    session: AsyncSession = Depends(get_session),
    embedder: BaseEmbedder = Depends(get_embedder),
) -> SearchResponse:
    """Return the passages nearest to `query`, ranked.

    Every search is recorded in `queries` and `retrieval_hits`, so "what did this query actually
    return, and in what order?" is answerable afterwards. The response carries the `query_id` for
    exactly that.
    """
    settings = get_settings()
    k = min(payload.k or settings.search_default_k, settings.search_max_k)

    outcome = await retrieve(
        session, query=payload.query, k=k, embedder=embedder, log=settings.log_queries
    )

    return SearchResponse(
        query=outcome.query,
        k=outcome.k,
        embedding_model=outcome.embedding_model,
        latency_ms=outcome.latency_ms,
        result_count=len(outcome.results),
        query_id=outcome.query_id,
        warning=outcome.warning,
        results=[
            SearchHit(
                rank=hit.rank,
                score=hit.score,
                chunk_id=hit.chunk_id,
                document_id=hit.document_id,
                document_title=hit.document_title,
                doc_version=hit.doc_version,
                publisher=hit.publisher,
                licence=hit.licence,
                source_url=hit.source_url,
                heading_path=hit.heading_path,
                text=hit.text,
                token_count=hit.token_count,
            )
            for hit in outcome.results
        ],
    )
