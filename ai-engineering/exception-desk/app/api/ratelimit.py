"""Guardrails for a public demo key.

A deployed demo points at a paid provider and anyone can reach it. The plan named an
unrate-limited public key as the one pitfall that costs real money, so there are three checks
and **the order is the design**:

1. **Authenticate** — is this a key we issued, and is it still live?
2. **Rate limit** — how many requests has this key made in the current minute?
3. **Budget** — how many tokens has the service spent today, across every key?

All three run before the request reaches a handler, which is the only place they can run and
still be limits. A check that happens after the model call is a report.

The token budget is global rather than per-key on purpose: the thing being bounded is the bill,
and the bill does not care which key spent it. A per-key cap invites the failure mode where
five keys each stay comfortably under their limit.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import Annotated

from fastapi import Depends, Header, HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import db_session, settings_dep
from app.config import Settings
from app.db.models import ApiKeyRow, ApiKeyUsageRow, LlmCallRow

#: Seconds in a rate-limit window. Fixed, not sliding — see the note in `count_this_minute`.
WINDOW_SECONDS = 60


def hash_key(raw: str) -> str:
    """sha256 hex of a presented key.

    The plaintext is never stored, never logged, and never written to an exception message.
    Verification is a hash comparison, so there is nothing to gain by keeping it.
    """
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "ApiKey"},
    )


async def find_key(session: AsyncSession, raw: str) -> ApiKeyRow | None:
    """The live key matching this secret, or None.

    A revoked key is reported as unknown rather than as revoked: telling an unauthenticated
    caller that a key *exists but is disabled* confirms the secret was real.
    """
    stmt = select(ApiKeyRow).where(ApiKeyRow.key_hash == hash_key(raw))
    key = (await session.execute(stmt)).scalar_one_or_none()
    return key if key is not None and key.active else None


async def count_this_minute(session: AsyncSession, api_key_id: object) -> int:
    """Increment and return this key's request count for the current window.

    One statement: the upsert and the read are the same round trip, so two concurrent
    requests cannot both read the old count and both decide they are under the limit.

    The window is fixed rather than sliding, which lets a caller burst to roughly twice the
    limit across a boundary. A sliding log closes that gap at the cost of a row per request;
    for a demo key that is the wrong trade.
    """
    window = datetime.now(UTC).replace(second=0, microsecond=0)
    stmt = (
        pg_insert(ApiKeyUsageRow)
        .values(api_key_id=api_key_id, window_start=window, request_count=1)
        .on_conflict_do_update(
            index_elements=["api_key_id", "window_start"],
            set_={"request_count": ApiKeyUsageRow.request_count + 1},
        )
        .returning(ApiKeyUsageRow.request_count)
    )
    count = int((await session.execute(stmt)).scalar_one())
    await session.commit()
    return count


async def tokens_used_today(session: AsyncSession) -> int:
    """Input plus output tokens recorded since midnight UTC.

    Read from ``llm_calls`` rather than a separate usage table. The calls table is already the
    authoritative record of what was spent, and a second counter is a second thing that can
    disagree with it.
    """
    since = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    stmt = select(
        func.coalesce(func.sum(LlmCallRow.input_tokens + LlmCallRow.output_tokens), 0)
    ).where(LlmCallRow.created_at >= since)
    return int((await session.execute(stmt)).scalar_one())


async def budget_exhausted(session: AsyncSession, settings: Settings) -> tuple[bool, int, int]:
    """(over_budget, used, cap). A cap of zero or less disables the check."""
    if settings.daily_token_cap <= 0:
        return False, 0, 0
    used = await tokens_used_today(session)
    return used >= settings.daily_token_cap, used, settings.daily_token_cap


async def require_api_key(
    session: Annotated[AsyncSession, Depends(db_session)],
    settings: Annotated[Settings, Depends(settings_dep)],
    x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,
) -> None:
    """Authenticate, rate-limit, then check the daily budget — in that order.

    Disabled entirely when ``ENFORCE_API_KEY`` is false, so a fresh clone's curl examples work
    with no setup. It is on in the deployed environment, which is the only place it matters.
    """
    if not settings.enforce_api_key:
        return

    if not x_api_key:
        raise _unauthorized("missing X-API-Key")

    key = await find_key(session, x_api_key)
    if key is None:
        raise _unauthorized("unknown or revoked X-API-Key")

    if key.requests_per_minute > 0:
        count = await count_this_minute(session, key.id)
        if count > key.requests_per_minute:
            retry_after = WINDOW_SECONDS - datetime.now(UTC).second
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=(
                    f"rate limit is {key.requests_per_minute} requests/minute for this key; "
                    f"try again in {retry_after}s"
                ),
                headers={"Retry-After": str(retry_after)},
            )

    over, used, cap = await budget_exhausted(session, settings)
    if over:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=(
                f"daily token budget exhausted ({used}/{cap}). The demo resets at 00:00 UTC. "
                "Run it locally with LLM_PROVIDER=mock for unlimited offline triage."
            ),
            headers={"Retry-After": "3600"},
        )
