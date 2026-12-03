"""Embed every chunk that needs it.

Run from the project root:  python -m scripts.embed_corpus [--limit N] [--check]

Idempotent and resumable: a chunk is skipped when it already carries a vector from the current
model, so this is safe to re-run after an interruption and is the correct action after changing
`EMBEDDING_MODEL` — every chunk becomes eligible again and the whole corpus is re-embedded.
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from sqlalchemy import text

from app.config import get_settings
from app.db.session import SessionLocal, engine
from app.embedding import make_embedder
from app.pipeline.embed import embed_pending


async def report(session) -> None:
    rows = await session.execute(
        text(
            "SELECT coalesce(embedding_model, '(unembedded)') AS model, count(*) "
            "FROM chunks GROUP BY 1 ORDER BY 2 DESC"
        )
    )
    for model, count in rows.all():
        print(f"  {model:<28} {count:>6} chunks")


async def main(*, limit: int | None, check_only: bool) -> int:
    settings = get_settings()
    embedder = make_embedder(settings)
    print(f"  embedder: {embedder.model_name} ({settings.embedding_provider}), dim {embedder.dim}")

    try:
        async with SessionLocal() as session:
            if check_only:
                print("\n  current state:")
                await report(session)
                return 0

            outcome = await embed_pending(session, embedder, limit=limit)
            print(
                f"\n  embedded {outcome.embedded} chunks in {outcome.batches} batches "
                f"with {outcome.model_name}"
            )
            print("\n  current state:")
            await report(session)
    finally:
        await embedder.aclose()
        await engine.dispose()
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=None, help="embed at most N chunks")
    parser.add_argument(
        "--check",
        action="store_true",
        help="report what is embedded without embedding anything",
    )
    args = parser.parse_args()
    sys.exit(asyncio.run(main(limit=args.limit, check_only=args.check)))
