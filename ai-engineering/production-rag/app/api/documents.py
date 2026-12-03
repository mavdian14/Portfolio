"""Document endpoints: ingest, list, inspect, delete."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import repo
from app.db.session import get_session
from app.domain.models import (
    ChunkOut,
    DocumentCreate,
    DocumentDetail,
    DocumentListOut,
    DocumentOut,
    IngestResult,
)
from app.pipeline.ingest import DocumentTooLargeError, ingest_document

router = APIRouter(prefix="/documents", tags=["documents"])


@router.post("", response_model=IngestResult, status_code=status.HTTP_201_CREATED)
async def create_document(
    payload: DocumentCreate,
    session: AsyncSession = Depends(get_session),
) -> IngestResult:
    """Ingest a document.

    Idempotent on the sha256 of `text`: ingesting the same content twice returns the existing
    document with `duplicate: true` rather than creating a second copy that would compete with
    the first in the index. The status is 201 in both cases — the body's `duplicate` flag is the
    thing to branch on, so a client that ignores it still behaves correctly.
    """
    try:
        outcome = await ingest_document(
            session,
            title=payload.title,
            text=payload.text,
            doc_type=payload.doc_type,
            source_path=payload.source_path,
            source_url=payload.source_url,
            publisher=payload.publisher,
            licence=payload.licence,
            attribution=payload.attribution,
            doc_version=payload.doc_version,
        )
    except DocumentTooLargeError as exc:
        raise HTTPException(status_code=status.HTTP_413_CONTENT_TOO_LARGE, detail=str(exc)) from exc

    return IngestResult(
        document_id=outcome.document_id,
        title=outcome.title,
        chunks=outcome.chunks,
        token_count=outcome.token_count,
        duplicate=outcome.duplicate,
    )


@router.get("", response_model=DocumentListOut)
async def list_documents(
    doc_type: str | None = Query(default=None, max_length=64),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_session),
) -> DocumentListOut:
    documents = await repo.list_documents(session, doc_type=doc_type, limit=limit, offset=offset)
    total = await repo.count_documents(session, doc_type=doc_type)
    return DocumentListOut(
        total=total,
        limit=limit,
        offset=offset,
        items=[DocumentOut.model_validate(d) for d in documents],
    )


@router.get("/{document_id}", response_model=DocumentDetail)
async def get_document(
    document_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
) -> DocumentDetail:
    """One document and its chunks in order — the audit view for a source.

    This is how you check a citation: find the chunk, read its `heading_path`, and confirm the
    passage says what the answer claimed it said.
    """
    document = await repo.get_document(session, document_id)
    if document is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="document not found")

    chunks = await repo.get_chunks(session, document_id)

    # Built from `DocumentOut` rather than by validating the ORM object straight into
    # `DocumentDetail`. The latter looks tidier and is wrong: `DocumentDetail` has a `chunks`
    # field, so Pydantic would read `document.chunks`, triggering a lazy load outside the
    # async context — a `MissingGreenlet` on every request for a single document.
    return DocumentDetail(
        **DocumentOut.model_validate(document).model_dump(),
        chunks=[ChunkOut.model_validate(c) for c in chunks],
    )


@router.delete("/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_document(
    document_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
) -> Response:
    deleted = await repo.delete_document(session, document_id)
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="document not found")
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
