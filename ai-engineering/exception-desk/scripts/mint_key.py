"""Mint, list and revoke demo API keys.

    python -m scripts.mint_key --label "portfolio demo"
    python -m scripts.mint_key --list
    python -m scripts.mint_key --revoke <id-prefix>

The key is printed **once** and never stored in recoverable form — the database holds only its
sha256. If you lose it, revoke it and mint another; that is the whole recovery story, and it is
the reason a leaked database does not leak the keys.

Run this against whatever ``DATABASE_URL`` points at. On a deployed instance that means running
it inside the container, which is why it is a module rather than a shell one-liner.
"""

from __future__ import annotations

import argparse
import asyncio
import secrets
import sys
from datetime import UTC, datetime

from sqlalchemy import select

from app.api.ratelimit import hash_key
from app.config import Settings
from app.db.models import ApiKeyRow
from app.db.session import dispose_engine, get_sessionmaker

#: 32 bytes of urlsafe base64. Long enough that guessing is not a strategy.
KEY_BYTES = 32


async def mint(label: str, requests_per_minute: int) -> int:
    raw = secrets.token_urlsafe(KEY_BYTES)
    async with get_sessionmaker()() as session:
        row = ApiKeyRow(
            key_hash=hash_key(raw), label=label, requests_per_minute=requests_per_minute
        )
        session.add(row)
        await session.commit()
        await session.refresh(row)
        key_id = row.id

    print()
    print("  key minted — copy it now, it cannot be recovered")
    print()
    print(f"    {raw}")
    print()
    print(f"  id       {key_id}")
    print(f"  label    {label}")
    print(f"  limit    {requests_per_minute} requests/minute")
    print()
    print("  use it:")
    print(f"    curl -H 'X-API-Key: {raw}' http://localhost:8000/exceptions")
    print()
    return 0


async def list_keys() -> int:
    async with get_sessionmaker()() as session:
        rows = (await session.execute(select(ApiKeyRow).order_by(ApiKeyRow.created_at))).scalars()
        found = list(rows)

    if not found:
        print("  no keys. mint one with: python -m scripts.mint_key --label demo")
        return 0

    print()
    print(f"  {'id':<38} {'label':<24} {'rpm':>4}  state")
    for row in found:
        state = "revoked" if not row.active else "active"
        print(f"  {str(row.id):<38} {row.label[:24]:<24} {row.requests_per_minute:>4}  {state}")
    print()
    return 0


async def revoke(prefix: str) -> int:
    async with get_sessionmaker()() as session:
        rows = list((await session.execute(select(ApiKeyRow))).scalars())
        matches = [r for r in rows if str(r.id).startswith(prefix)]
        if not matches:
            print(f"  no key id starts with {prefix!r}", file=sys.stderr)
            return 1
        if len(matches) > 1:
            print(f"  {prefix!r} matches {len(matches)} keys; be more specific", file=sys.stderr)
            return 1
        matches[0].revoked_at = datetime.now(UTC)
        await session.commit()
        print(f"  revoked {matches[0].id} ({matches[0].label})")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Mint, list and revoke demo API keys.")
    parser.add_argument("--label", default="demo", help="what this key is for")
    parser.add_argument(
        "--requests-per-minute",
        type=int,
        default=None,
        metavar="N",
        help="per-key ceiling (default: DEFAULT_REQUESTS_PER_MINUTE)",
    )
    parser.add_argument("--list", action="store_true", help="list keys and exit")
    parser.add_argument("--revoke", metavar="ID_PREFIX", help="revoke the key with this id prefix")
    return parser


async def main_async(args: argparse.Namespace) -> int:
    try:
        if args.list:
            return await list_keys()
        if args.revoke:
            return await revoke(args.revoke)
        rpm = args.requests_per_minute or Settings().default_requests_per_minute
        return await mint(args.label, rpm)
    finally:
        await dispose_engine()


def main() -> int:
    return asyncio.run(main_async(build_parser().parse_args()))


if __name__ == "__main__":
    sys.exit(main())
