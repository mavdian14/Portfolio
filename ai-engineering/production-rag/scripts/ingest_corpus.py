"""Ingest the whole corpus.

Run from the project root:  python -m scripts.ingest_corpus [--reset]

Reads `corpus/sources.py` for the metadata and the matching `.md` files for the text, so a
document cannot enter the index without its provenance. Ingestion is idempotent on content hash,
which makes this safe to run repeatedly — and makes `--reset` the only way to pick up a
re-chunked document whose text has not changed.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from sqlalchemy import text

from app.db.session import SessionLocal, engine
from app.pipeline.ingest import ingest_document
from corpus.sources import SOURCES

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CORPUS_DIR = PROJECT_ROOT / "corpus"


async def reset() -> None:
    async with SessionLocal() as session:
        # `TRUNCATE ... CASCADE` rather than a loop of deletes: it also resets the bigserial
        # sequence on `chunks`, so a fresh ingest produces the same chunk ids as a first run.
        await session.execute(text("TRUNCATE chunks, documents RESTART IDENTITY CASCADE"))
        await session.commit()
    print("  reset: all documents and chunks removed")


async def main(*, do_reset: bool) -> int:
    if do_reset:
        await reset()

    created = duplicated = failed = 0
    total_chunks = total_tokens = 0

    async with SessionLocal() as session:
        for source in SOURCES:
            path = CORPUS_DIR / f"{source.name}.md"
            if not path.exists():
                print(f"  MISSING {source.name}.md — run `python -m corpus.fetch` first")
                failed += 1
                continue

            outcome = await ingest_document(
                session,
                title=source.title,
                text=path.read_text(encoding="utf-8"),
                doc_type=source.doc_type,
                source_path=f"corpus/{source.name}.md",
                source_url=source.url,
                publisher=source.publisher,
                licence=source.licence_name,
                attribution=source.attribution,
            )

            if outcome.duplicate:
                duplicated += 1
                marker = "unchanged"
            else:
                created += 1
                marker = "ingested "
            total_chunks += outcome.chunks
            total_tokens += outcome.token_count
            print(f"  {marker} {source.name:<48} {outcome.chunks:>4} chunks")

    async with SessionLocal() as session:
        documents = await session.execute(text("SELECT count(*) FROM documents"))
        chunks = await session.execute(text("SELECT count(*) FROM chunks"))

    print(
        f"\n  {created} ingested, {duplicated} unchanged, {failed} failed\n"
        f"  database now holds {documents.scalar_one()} documents "
        f"and {chunks.scalar_one()} chunks"
    )
    await engine.dispose()
    return 1 if failed else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--reset",
        action="store_true",
        help="delete every document first, so re-chunking is an explicit choice",
    )
    args = parser.parse_args()
    sys.exit(asyncio.run(main(do_reset=args.reset)))
