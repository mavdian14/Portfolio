"""The demo-key guardrails: authentication, the per-key rate limit, and the daily budget.

Every test here is about *order* as much as behaviour. The three checks only mean anything if
they run before the work does, so the tests assert on what was refused rather than on what was
allowed.
"""

from __future__ import annotations

import secrets
from collections.abc import Callable
from typing import Any

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.ratelimit import (
    WINDOW_SECONDS,
    budget_exhausted,
    count_this_minute,
    find_key,
    hash_key,
    tokens_used_today,
)
from app.db.models import ApiKeyRow, LlmCallRow

NOTE = (
    "Following up on PO-88411 for the M 4K25 RGB (CHR-M4K25-RGB) — our production line is "
    "fully committed through December, so we cannot confirm the Nov 14 date."
)


async def _mint(session: AsyncSession, *, label: str = "test", rpm: int = 30) -> tuple[str, Any]:
    """Insert a key and return (plaintext, row). The plaintext exists only here and in the
    caller's local scope — which is the same deal the minting script offers."""
    raw = f"test-{secrets.token_urlsafe(24)}"
    row = ApiKeyRow(key_hash=hash_key(raw), label=label, requests_per_minute=rpm)
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return raw, row


async def _spend(session: AsyncSession, tokens: int) -> None:
    """Record a model call worth `tokens` total, as the pipeline would."""
    session.add(
        LlmCallRow(
            provider="mock",
            model="mock",
            prompt_version="v2",
            input_tokens=tokens,
            output_tokens=0,
        )
    )
    await session.commit()


# --------------------------------------------------------------------------------------
# Hashing
# --------------------------------------------------------------------------------------


def test_hash_is_stable_and_hex() -> None:
    assert hash_key("abc") == hash_key("abc")
    assert len(hash_key("abc")) == 64
    assert all(c in "0123456789abcdef" for c in hash_key("abc"))


def test_hash_differs_per_key() -> None:
    assert hash_key("a") != hash_key("b")


def test_the_plaintext_never_appears_in_the_stored_value() -> None:
    raw = "super-secret-value"
    assert raw not in hash_key(raw)


# --------------------------------------------------------------------------------------
# Authentication
# --------------------------------------------------------------------------------------


async def test_enforcement_off_needs_no_key(client: AsyncClient) -> None:
    """A fresh clone's curl examples have to work with no setup."""
    assert (await client.post("/exceptions", json={"text": NOTE})).status_code == 202


async def test_missing_key_is_401(app_with: Callable[..., Any]) -> None:
    async with app_with(enforce_api_key=True) as (client, _):
        r = await client.post("/exceptions", json={"text": NOTE})

    assert r.status_code == 401
    assert r.headers["www-authenticate"] == "ApiKey"


async def test_unknown_key_is_401(app_with: Callable[..., Any]) -> None:
    async with app_with(enforce_api_key=True) as (client, _):
        r = await client.post(
            "/exceptions", json={"text": NOTE}, headers={"X-API-Key": "not-a-real-key"}
        )

    assert r.status_code == 401


async def test_a_valid_key_is_accepted(
    app_with: Callable[..., Any], session: AsyncSession
) -> None:
    raw, _ = await _mint(session)

    async with app_with(enforce_api_key=True) as (client, _):
        r = await client.post(
            "/exceptions", json={"text": NOTE}, headers={"X-API-Key": raw}
        )

    assert r.status_code == 202


async def test_a_revoked_key_is_401(
    app_with: Callable[..., Any], session: AsyncSession
) -> None:
    raw, row = await _mint(session)
    row.revoked_at = row.created_at
    await session.commit()

    async with app_with(enforce_api_key=True) as (client, _):
        r = await client.post(
            "/exceptions", json={"text": NOTE}, headers={"X-API-Key": raw}
        )

    assert r.status_code == 401


async def test_a_revoked_key_reads_as_unknown_not_revoked(session: AsyncSession) -> None:
    """Confirming that a key exists but is disabled confirms the secret was real. An
    unauthenticated caller gets the same answer either way."""
    raw, row = await _mint(session)
    row.revoked_at = row.created_at
    await session.commit()

    assert await find_key(session, raw) is None


async def test_the_read_only_queue_is_guarded_too(
    app_with: Callable[..., Any]
) -> None:
    """The guard is on the router, not on the write handlers. A public read of every
    supplier exception is not a smaller problem than a public write."""
    async with app_with(enforce_api_key=True) as (client, _):
        r = await client.get("/exceptions")

    assert r.status_code == 401


async def test_health_checks_stay_open(app_with: Callable[..., Any]) -> None:
    """A health check that needs a credential does not run when you need it most."""
    async with app_with(enforce_api_key=True) as (client, _):
        assert (await client.get("/healthz")).status_code == 200
        assert (await client.get("/readyz")).status_code == 200


# --------------------------------------------------------------------------------------
# Rate limiting
# --------------------------------------------------------------------------------------


async def test_the_counter_increments_within_a_window(session: AsyncSession) -> None:
    _, row = await _mint(session, rpm=10)
    assert await count_this_minute(session, row.id) == 1
    assert await count_this_minute(session, row.id) == 2
    assert await count_this_minute(session, row.id) == 3


async def test_requests_up_to_the_limit_are_allowed(
    app_with: Callable[..., Any], session: AsyncSession
) -> None:
    raw, _ = await _mint(session, rpm=3)

    async with app_with(enforce_api_key=True) as (client, _):
        codes = [
            (
                await client.post(
                    "/exceptions", json={"text": f"{NOTE} {n}"}, headers={"X-API-Key": raw}
                )
            ).status_code
            for n in range(3)
        ]

    assert codes == [202, 202, 202]


async def test_the_request_over_the_limit_is_429(
    app_with: Callable[..., Any], session: AsyncSession
) -> None:
    raw, _ = await _mint(session, rpm=2)

    async with app_with(enforce_api_key=True) as (client, _):
        for n in range(2):
            await client.post(
                "/exceptions", json={"text": f"{NOTE} {n}"}, headers={"X-API-Key": raw}
            )
        r = await client.post(
            "/exceptions", json={"text": f"{NOTE} over"}, headers={"X-API-Key": raw}
        )

    assert r.status_code == 429
    assert "rate limit is 2 requests/minute" in r.json()["detail"]
    retry_after = int(r.headers["retry-after"])
    assert 0 < retry_after <= WINDOW_SECONDS


async def test_the_limiter_is_per_key(
    app_with: Callable[..., Any], session: AsyncSession
) -> None:
    """Two keys, two budgets. A shared counter would let one caller starve another."""
    first, _ = await _mint(session, label="one", rpm=1)
    second, _ = await _mint(session, label="two", rpm=1)

    async with app_with(enforce_api_key=True) as (client, _):
        a = await client.post("/exceptions", json={"text": NOTE}, headers={"X-API-Key": first})
        b = await client.post(
            "/exceptions", json={"text": f"{NOTE} two"}, headers={"X-API-Key": second}
        )

    assert (a.status_code, b.status_code) == (202, 202)


async def test_the_limit_does_not_leak_across_keys(
    app_with: Callable[..., Any], session: AsyncSession
) -> None:
    first, _ = await _mint(session, label="one", rpm=1)
    second, _ = await _mint(session, label="two", rpm=1)

    async with app_with(enforce_api_key=True) as (client, _):
        await client.post("/exceptions", json={"text": NOTE}, headers={"X-API-Key": first})
        # `first` is now exhausted...
        exhausted = await client.post(
            "/exceptions", json={"text": f"{NOTE} again"}, headers={"X-API-Key": first}
        )
        # ...but `second` is untouched.
        fresh = await client.post(
            "/exceptions", json={"text": f"{NOTE} other"}, headers={"X-API-Key": second}
        )

    assert exhausted.status_code == 429
    assert fresh.status_code == 202


async def test_a_zero_limit_means_unlimited(
    app_with: Callable[..., Any], session: AsyncSession
) -> None:
    """Zero is the escape hatch for a trusted internal caller, and it has to be deliberate."""
    raw, _ = await _mint(session, rpm=0)

    async with app_with(enforce_api_key=True) as (client, _):
        codes = [
            (
                await client.post(
                    "/exceptions", json={"text": f"{NOTE} {n}"}, headers={"X-API-Key": raw}
                )
            ).status_code
            for n in range(5)
        ]

    assert codes == [202] * 5


# --------------------------------------------------------------------------------------
# The daily budget
# --------------------------------------------------------------------------------------


async def test_tokens_used_today_sums_input_and_output(session: AsyncSession) -> None:
    await _spend(session, 1000)
    await _spend(session, 500)
    assert await tokens_used_today(session) == 1500


async def test_no_calls_means_zero_tokens(session: AsyncSession) -> None:
    assert await tokens_used_today(session) == 0


async def test_a_cap_of_zero_disables_the_check(session: AsyncSession) -> None:
    from app.config import Settings

    await _spend(session, 10_000_000)
    settings = Settings()
    settings.daily_token_cap = 0
    over, used, cap = await budget_exhausted(session, settings)
    assert (over, used, cap) == (False, 0, 0)


async def test_spending_past_the_cap_is_reported(session: AsyncSession) -> None:
    from app.config import Settings

    settings = Settings()
    settings.daily_token_cap = 1000
    await _spend(session, 1001)
    over, used, cap = await budget_exhausted(session, settings)
    assert over is True
    assert (used, cap) == (1001, 1000)


async def test_exactly_at_the_cap_is_over(session: AsyncSession) -> None:
    """The ceiling is a ceiling: spending exactly it means there is nothing left."""
    from app.config import Settings

    settings = Settings()
    settings.daily_token_cap = 1000
    await _spend(session, 1000)
    over, _, _ = await budget_exhausted(session, settings)
    assert over is True


async def test_an_exhausted_budget_is_429(
    app_with: Callable[..., Any], session: AsyncSession
) -> None:
    raw, _ = await _mint(session)
    await _spend(session, 10_000)

    async with app_with(enforce_api_key=True, daily_token_cap=1000) as (client, _):
        r = await client.post(
            "/exceptions", json={"text": NOTE}, headers={"X-API-Key": raw}
        )

    assert r.status_code == 429
    assert "daily token budget exhausted" in r.json()["detail"]
    # The message has to say what to do about it, or the demo just looks broken.
    assert "00:00 UTC" in r.json()["detail"]
    assert "LLM_PROVIDER=mock" in r.json()["detail"]


async def test_a_healthy_budget_is_allowed(
    app_with: Callable[..., Any], session: AsyncSession
) -> None:
    raw, _ = await _mint(session)
    await _spend(session, 100)

    async with app_with(enforce_api_key=True, daily_token_cap=10_000) as (client, _):
        r = await client.post(
            "/exceptions", json={"text": NOTE}, headers={"X-API-Key": raw}
        )

    assert r.status_code == 202


async def test_the_budget_is_global_not_per_key(
    app_with: Callable[..., Any], session: AsyncSession
) -> None:
    """The thing being bounded is the bill, and the bill does not care which key spent it.
    A per-key cap invites the failure mode where five keys each stay under their limit."""
    first, _ = await _mint(session, label="one")
    second, _ = await _mint(session, label="two")
    await _spend(session, 10_000)

    async with app_with(enforce_api_key=True, daily_token_cap=1000) as (client, _):
        a = await client.post("/exceptions", json={"text": NOTE}, headers={"X-API-Key": first})
        b = await client.post(
            "/exceptions", json={"text": f"{NOTE} two"}, headers={"X-API-Key": second}
        )

    assert (a.status_code, b.status_code) == (429, 429)


async def test_authentication_is_checked_before_the_budget(
    app_with: Callable[..., Any], session: AsyncSession
) -> None:
    """A caller with no key must not learn whether the budget is exhausted."""
    await _spend(session, 10_000)

    async with app_with(enforce_api_key=True, daily_token_cap=1000) as (client, _):
        r = await client.post("/exceptions", json={"text": NOTE})

    assert r.status_code == 401
    assert "budget" not in r.json()["detail"]
