"""Eval results over HTTP.

The harness itself is a CLI (`python -m evals.run`), not an endpoint. That is deliberate: it
calls `pipeline.triage` directly so it measures the extraction rather than the transport, and
it stays fast enough to run on every commit. Running it from a request handler would reintroduce
exactly the coupling the harness was designed to avoid.

So this router reads the artefacts the CLI writes. It answers the question a dashboard actually
has — *what did the last run score, and what is still failing* — without pretending to be able
to start one.

The report models live here rather than in `app/domain/models.py` on purpose: `app/domain/` is
the layer promoted from the study scripts and knows nothing about the service. An eval report is
a service artefact.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from app.api.deps import SettingsDep

router = APIRouter(tags=["evals"])


class EvalRunOut(BaseModel):
    """One harness run, as reported by `evals/run.py`."""

    ran_at: str | None = None
    git_sha: str | None = None
    provider: str
    model: str
    prompt_version: str
    cases: int
    accuracy: float | None = Field(
        default=None, description="Fraction of cases where every scored field matched."
    )
    accuracy_excluding_offline_gaps: float | None = Field(
        default=None,
        description=(
            "The same figure over the cases the offline provider can structurally answer. "
            "Both numbers are reported because neither alone is honest."
        ),
    )
    gated_cases: int
    offline_gap_cases: int
    hard_fails: int = Field(description="Cases failed outright for inventing a SKU.")
    errors: int
    per_field_accuracy: dict[str, dict[str, float | None]] = Field(default_factory=dict)
    by_group: dict[str, dict[str, Any]] = Field(default_factory=dict)
    latency_ms: dict[str, int] = Field(default_factory=dict)
    cost_usd: dict[str, float] = Field(default_factory=dict)


class EvalFailureOut(BaseModel):
    id: str
    group: str
    offline_gap: str | None = None
    error: str | None = None
    mismatches: list[str] = Field(default_factory=list)


class EvalHistoryEntry(BaseModel):
    file: str
    ran_at: str | None = None
    provider: str | None = None
    prompt_version: str | None = None
    accuracy: float | None = None


class EvalLatestOut(BaseModel):
    available: bool
    results_dir: str
    run: EvalRunOut | None = None
    failures: list[EvalFailureOut] = Field(default_factory=list)
    history: list[EvalHistoryEntry] = Field(default_factory=list)
    note: str = (
        "Scores against the mock provider measure the harness, not extraction quality: the "
        "expectations and the offline provider were written by the same hand. Run "
        "`python -m evals.run --provider anthropic` for a number about the model."
    )


def _load(path: Path) -> dict[str, Any] | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        # A half-written or corrupt artefact is skipped rather than 500-ing the endpoint. The
        # eval results are diagnostic; failing the request that reports them helps nobody.
        return None


def _history(results_dir: Path, limit: int) -> list[EvalHistoryEntry]:
    """Newest first. Filenames are timestamp-prefixed, so sorting by name is sorting by time."""
    entries: list[EvalHistoryEntry] = []
    for path in sorted(results_dir.glob("*.json"), reverse=True)[:limit]:
        payload = _load(path)
        summary = (payload or {}).get("summary", {})
        entries.append(
            EvalHistoryEntry(
                file=path.name,
                ran_at=(payload or {}).get("ran_at"),
                provider=summary.get("provider"),
                prompt_version=summary.get("prompt_version"),
                accuracy=summary.get("accuracy"),
            )
        )
    return entries


@router.get(
    "/evals/latest",
    response_model=EvalLatestOut,
    summary="The last eval run, and what it is still failing",
)
async def latest(
    settings: SettingsDep,
    history: Annotated[int, Query(ge=0, le=50, description="how many past runs to list")] = 5,
) -> EvalLatestOut:
    """Read the newest results file written by `evals/run.py`.

    Returns `available: false` with an empty run rather than a 404 when nothing has been run
    yet. A dashboard that has to distinguish "no results" from "no such endpoint" is a
    dashboard that gets it wrong.
    """
    results_dir = Path(settings.evals_results_dir)
    files = sorted(results_dir.glob("*.json"), reverse=True) if results_dir.is_dir() else []
    entries = _history(results_dir, history)

    if not files:
        return EvalLatestOut(available=False, results_dir=str(results_dir), history=entries)

    payload = _load(files[0])
    if payload is None:
        return EvalLatestOut(available=False, results_dir=str(results_dir), history=entries)

    summary = payload.get("summary", {})
    failures = [
        EvalFailureOut(
            id=case["case_id"],
            group=case["group"],
            offline_gap=case.get("offline_gap"),
            error=case.get("error"),
            mismatches=case.get("mismatches", []),
        )
        for case in payload.get("cases", [])
        if not case.get("passed")
    ]

    return EvalLatestOut(
        available=True,
        results_dir=str(results_dir),
        run=EvalRunOut(
            ran_at=payload.get("ran_at"),
            git_sha=payload.get("git_sha"),
            **{k: summary.get(k) for k in ("provider", "model", "prompt_version")},
            cases=summary.get("cases", 0),
            accuracy=summary.get("accuracy"),
            accuracy_excluding_offline_gaps=summary.get("accuracy_excluding_offline_gaps"),
            gated_cases=summary.get("gated_cases", 0),
            offline_gap_cases=summary.get("offline_gap_cases", 0),
            hard_fails=summary.get("hard_fails", 0),
            errors=summary.get("errors", 0),
            per_field_accuracy=summary.get("per_field_accuracy", {}),
            by_group=summary.get("by_group", {}),
            latency_ms=summary.get("latency_ms", {}),
            cost_usd=summary.get("cost_usd", {}),
        ),
        failures=failures,
        history=entries,
    )
