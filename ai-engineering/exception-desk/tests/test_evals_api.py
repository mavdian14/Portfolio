"""`GET /evals/latest`.

The endpoint reads artefacts a CLI wrote, so most of these tests are about the edges of that
arrangement: no results yet, a half-written file, and a file whose shape is not what the model
expects.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from httpx import AsyncClient

NOTE = (
    "Following up on PO-88411 for the M 4K25 RGB (CHR-M4K25-RGB) — our production line is "
    "fully committed through December, so we cannot confirm the Nov 14 date."
)


def _summary(**overrides: Any) -> dict[str, Any]:
    base = {
        "provider": "mock",
        "model": "mock",
        "prompt_version": "v2",
        "cases": 55,
        "accuracy": 0.8727,
        "accuracy_excluding_offline_gaps": 1.0,
        "gated_cases": 48,
        "offline_gap_cases": 7,
        "hard_fails": 0,
        "errors": 0,
        "per_field_accuracy": {
            "sku": {"all": 1.0, "gated": 1.0},
            "severity": {"all": 1.0, "gated": 1.0},
        },
        "by_group": {"triage": {"cases": 40, "accuracy": 0.85}},
        "latency_ms": {"p50": 0, "p95": 0, "max": 1},
        "cost_usd": {"total": 0.0, "per_case": 0.0},
    }
    base.update(overrides)
    return base


def _write(directory: Path, name: str, summary: dict[str, Any], cases: list | None = None) -> Path:
    path = directory / name
    path.write_text(
        json.dumps(
            {
                "summary": summary,
                "ran_at": "2026-11-22T00:00:00+00:00",
                "git_sha": "abc1234",
                "cases": cases or [],
            }
        ),
        encoding="utf-8",
    )
    return path


async def test_no_results_yet_is_not_a_404(
    app_with: Callable[..., Any], tmp_path: Path
) -> None:
    """A dashboard has to distinguish "nothing has run" from "no such endpoint". A 404 makes
    that distinction impossible to act on."""
    async with app_with(evals_results_dir=str(tmp_path)) as (client, _):
        r = await client.get("/evals/latest")

    assert r.status_code == 200
    body = r.json()
    assert body["available"] is False
    assert body["run"] is None
    assert body["history"] == []


async def test_a_results_file_is_reported(
    app_with: Callable[..., Any], tmp_path: Path
) -> None:
    _write(tmp_path, "20261122T000000Z-mock-v2.json", _summary())

    async with app_with(evals_results_dir=str(tmp_path)) as (client, _):
        body = (await client.get("/evals/latest")).json()

    assert body["available"] is True
    run = body["run"]
    assert run["prompt_version"] == "v2"
    assert run["accuracy"] == 0.8727
    assert run["accuracy_excluding_offline_gaps"] == 1.0
    assert run["gated_cases"] == 48
    assert run["git_sha"] == "abc1234"
    # Both numbers are present on purpose: neither alone is an honest summary.
    assert run["accuracy"] != run["accuracy_excluding_offline_gaps"]


async def test_failures_are_listed_with_their_reason(
    app_with: Callable[..., Any], tmp_path: Path
) -> None:
    _write(
        tmp_path,
        "20261122T000000Z-mock-v2.json",
        _summary(),
        cases=[
            {"case_id": "t01", "group": "triage", "passed": True, "mismatches": []},
            {
                "case_id": "t04",
                "group": "triage",
                "passed": False,
                "offline_gap": "no allocation-error classifier",
                "mismatches": ["root_cause: expected 'allocation_error', got 'none'"],
            },
        ],
    )

    async with app_with(evals_results_dir=str(tmp_path)) as (client, _):
        body = (await client.get("/evals/latest")).json()

    assert len(body["failures"]) == 1
    failure = body["failures"][0]
    assert failure["id"] == "t04"
    assert failure["offline_gap"] == "no allocation-error classifier"
    assert failure["mismatches"]


async def test_the_newest_run_wins(app_with: Callable[..., Any], tmp_path: Path) -> None:
    """Filenames are timestamp-prefixed, so sorting by name is sorting by time."""
    _write(tmp_path, "20261120T000000Z-mock-v1.json", _summary(prompt_version="v1", accuracy=0.76))
    _write(tmp_path, "20261122T000000Z-mock-v2.json", _summary(prompt_version="v2", accuracy=0.87))

    async with app_with(evals_results_dir=str(tmp_path)) as (client, _):
        body = (await client.get("/evals/latest")).json()

    assert body["run"]["prompt_version"] == "v2"
    assert [h["prompt_version"] for h in body["history"]] == ["v2", "v1"]


async def test_history_can_be_limited(app_with: Callable[..., Any], tmp_path: Path) -> None:
    for day in range(1, 6):
        _write(tmp_path, f"2026112{day}T000000Z-mock-v2.json", _summary())

    async with app_with(evals_results_dir=str(tmp_path)) as (client, _):
        body = (await client.get("/evals/latest", params={"history": 2})).json()

    assert len(body["history"]) == 2


async def test_a_corrupt_file_does_not_500(
    app_with: Callable[..., Any], tmp_path: Path
) -> None:
    """Eval results are diagnostic. Failing the request that reports them helps nobody."""
    (tmp_path / "20261122T000000Z-mock-v2.json").write_text("{ not json", encoding="utf-8")

    async with app_with(evals_results_dir=str(tmp_path)) as (client, _):
        r = await client.get("/evals/latest")

    assert r.status_code == 200
    assert r.json()["available"] is False


async def test_a_corrupt_file_does_not_hide_a_good_one(
    app_with: Callable[..., Any], tmp_path: Path
) -> None:
    _write(tmp_path, "20261121T000000Z-mock-v2.json", _summary(accuracy=0.9))
    (tmp_path / "20261122T000000Z-mock-v2.json").write_text("{ not json", encoding="utf-8")

    async with app_with(evals_results_dir=str(tmp_path)) as (client, _):
        body = (await client.get("/evals/latest")).json()

    # The newest file is unreadable, so the endpoint reports unavailable rather than silently
    # presenting an older run as current — a stale number presented as fresh is worse than none.
    assert body["available"] is False
    assert len(body["history"]) == 2


async def test_a_missing_directory_is_not_an_error(
    app_with: Callable[..., Any], tmp_path: Path
) -> None:
    async with app_with(evals_results_dir=str(tmp_path / "nope")) as (client, _):
        r = await client.get("/evals/latest")

    assert r.status_code == 200
    assert r.json()["available"] is False


async def test_the_response_says_what_the_offline_number_means(
    app_with: Callable[..., Any], tmp_path: Path
) -> None:
    """The caveat travels with the data. A number that can be screenshotted without its
    caveat is a number that will be misread."""
    _write(tmp_path, "20261122T000000Z-mock-v2.json", _summary())

    async with app_with(evals_results_dir=str(tmp_path)) as (client, _):
        body = (await client.get("/evals/latest")).json()

    assert "harness" in body["note"]
    assert "not extraction quality" in body["note"]
    assert "--provider" in body["note"]


async def test_the_endpoint_does_not_run_the_harness(
    app_with: Callable[..., Any], tmp_path: Path
) -> None:
    """It reads artefacts. Running the harness here would reintroduce the coupling the
    harness exists to avoid — and would spend money on every dashboard refresh."""
    async with app_with(evals_results_dir=str(tmp_path)) as (client, _):
        before = set(tmp_path.iterdir())
        await client.get("/evals/latest")
        after = set(tmp_path.iterdir())

    assert before == after


async def test_the_queue_still_works_alongside_it(client: AsyncClient) -> None:
    """A cheap smoke test that registering the router did not disturb the rest of the app."""
    assert (await client.post("/exceptions", json={"text": NOTE})).status_code == 202
