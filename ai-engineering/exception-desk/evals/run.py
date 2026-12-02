"""The eval harness.

Scores the triage pipeline against a golden set and gates on the result.

**It calls the pipeline directly, not over HTTP.** Two reasons: it measures the extraction
rather than the transport, and it stays fast enough to run on every commit. That constraint is
why `pipeline/triage.py` is importable without FastAPI.

**What the score does and does not mean.** Against the mock provider this number measures the
*harness* — that the golden set parses, the scorer agrees with itself, and a code change that
alters an answer shows up as a failure. It does not measure extraction quality, because the
offline provider is deterministic code written by the same person who wrote the expectations.
Against a real provider it measures quality, and costs money to do so.

Usage:

    python -m evals.run                     # score, print a report, write results/
    python -m evals.run --fail-under 0.85   # CI: exit 1 below the threshold
    python -m evals.run --prompt-version v2 # score a different prompt set
    python -m evals.run --json              # machine-readable summary on stdout
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import statistics
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.config import Settings
from app.domain.inventory import INVENTORY
from app.llm import make_client
from app.pipeline.triage import TerminalTriageError, triage

GOLDEN_DIR = Path(__file__).resolve().parent / "golden"
RESULTS_DIR = Path(__file__).resolve().parent / "results"

#: Compared for exact equality. These are the fields a planner acts on.
EXACT_FIELDS = ("sku", "severity", "root_cause", "requires_escalation")

#: Compared within a relative tolerance, because a float that "should" be 3.55 may come back
#: as 3.5499999 from a model that did the arithmetic in prose.
NUMERIC_FIELDS = ("weeks_of_cover", "lead_time_impact_days")
NUMERIC_TOLERANCE = 0.20

#: The sentinel the pipeline uses when no SKU could be resolved. Not an invented SKU — it is
#: the honest answer, and several golden cases expect it.
UNRESOLVED = "UNKNOWN"

#: A SKU-shaped token: one of the real prefixes, a hyphen, then alphanumerics. Derived from the
#: master data rather than hard-coded, so adding a SKU family cannot silently widen the check.
_PREFIXES = sorted({sku.split("-")[0] for sku in INVENTORY}, key=len, reverse=True)
_SKU_SHAPED = re.compile(r"\b(?:" + "|".join(_PREFIXES) + r")-[A-Z0-9][A-Z0-9-]*\b")


def invented_skus(text: str) -> list[str]:
    """SKU-shaped tokens in the text that are not in the master data.

    Scanned across the free-text fields as well as the `sku` field: a model that invents a part
    number in its rationale has invented it just as surely as one that puts it in the record.
    """
    return sorted({m.group(0) for m in _SKU_SHAPED.finditer(text) if m.group(0) not in INVENTORY})


@dataclass
class CaseResult:
    case_id: str
    group: str
    offline_gap: str | None
    passed: bool
    hard_fail: str | None = None
    mismatches: list[str] = field(default_factory=list)
    expected: dict[str, Any] = field(default_factory=dict)
    produced: dict[str, Any] = field(default_factory=dict)
    latency_ms: int = 0
    cost_usd: float = 0.0
    error: str | None = None


def score_case(expected: dict[str, Any], produced: dict[str, Any]) -> tuple[list[str], str | None]:
    """Return (mismatches, hard_fail).

    A hard fail short-circuits everything else. An invented SKU means the record is fabricated,
    and a fabricated record that happens to get the severity right is still fabricated.
    """
    # The `sku` field is scanned along with the prose. An earlier version filtered the sku
    # field's own value out of the result to avoid double-reporting it, which meant the most
    # likely place to find an invented SKU was the one place the check could not see.
    scanned = " ".join(
        str(produced.get(f, "")) for f in ("sku", "recommended_action", "rationale")
    )
    invented = invented_skus(scanned)
    if invented:
        reason = f"invented SKU(s): {', '.join(invented)}"
        return [reason], reason

    mismatches: list[str] = []
    for name in EXACT_FIELDS:
        if name not in expected:
            continue
        want, got = expected[name], produced.get(name)
        if want != got:
            mismatches.append(f"{name}: expected {want!r}, got {got!r}")

    for name in NUMERIC_FIELDS:
        if name not in expected:
            continue
        want, got = expected[name], produced.get(name)
        if want is None or got is None:
            if want != got:
                mismatches.append(f"{name}: expected {want!r}, got {got!r}")
            continue
        tolerance = abs(float(want)) * NUMERIC_TOLERANCE
        if abs(float(got) - float(want)) > tolerance:
            mismatches.append(f"{name}: expected {want} (±20%), got {got}")

    return mismatches, None


async def run_case(
    case: dict[str, Any],
    group: str,
    settings: Settings,
    client: Any,
    semaphore: asyncio.Semaphore,
) -> CaseResult:
    expected = case["expect"]
    result = CaseResult(
        case_id=case["id"],
        group=group,
        offline_gap=case.get("offline_gap"),
        passed=False,
        expected=expected,
    )

    async with semaphore:
        started = time.perf_counter()
        try:
            outcome = await triage(case["raw_text"], client=client, settings=settings)
        except TerminalTriageError as exc:
            result.error = f"terminal: {exc}"
            result.latency_ms = int((time.perf_counter() - started) * 1000)
            return result
        except Exception as exc:  # noqa: BLE001 - a crash is a case failure, not a harness crash
            result.error = f"{type(exc).__name__}: {exc}"
            result.latency_ms = int((time.perf_counter() - started) * 1000)
            return result

    record = outcome.record
    produced = {
        "sku": record.sku,
        "severity": record.severity,
        "root_cause": record.root_cause,
        "weeks_of_cover": record.weeks_of_cover,
        "lead_time_impact_days": record.lead_time_impact_days,
        "requires_escalation": record.requires_escalation,
        "recommended_action": record.recommended_action,
        "rationale": record.rationale,
    }
    result.produced = produced
    result.latency_ms = outcome.latency_ms or int((time.perf_counter() - started) * 1000)
    result.cost_usd = float(outcome.cost_usd)

    mismatches, hard_fail = score_case(expected, produced)
    result.mismatches = mismatches
    result.hard_fail = hard_fail
    result.passed = not mismatches and hard_fail is None
    return result


def load_cases() -> list[tuple[str, dict[str, Any]]]:
    cases: list[tuple[str, dict[str, Any]]] = []
    for group, name in (("triage", "triage_cases.jsonl"), ("edge", "edge_cases.jsonl")):
        path = GOLDEN_DIR / name
        if not path.is_file():
            raise SystemExit(f"missing golden file: {path}")
        with path.open(encoding="utf-8") as fh:
            for line_no, line in enumerate(fh, 1):
                if line.strip():
                    try:
                        cases.append((group, json.loads(line)))
                    except json.JSONDecodeError as exc:
                        raise SystemExit(f"{path}:{line_no}: {exc}") from exc
    return cases


def summarise(results: list[CaseResult], settings: Settings, client: Any) -> dict[str, Any]:
    def rate(subset: list[CaseResult]) -> float | None:
        return round(sum(r.passed for r in subset) / len(subset), 4) if subset else None

    gated = [r for r in results if r.offline_gap is None]
    latencies = sorted(r.latency_ms for r in results)
    p50 = statistics.median(latencies) if latencies else 0
    p95 = latencies[min(len(latencies) - 1, int(len(latencies) * 0.95))] if latencies else 0

    # Two columns, because they answer different questions. "all" is the honest headline;
    # "gated" is what the threshold measures, and the difference is the offline provider's
    # structural blind spots rather than anything about the pipeline.
    def field_rate(name: str, subset: list[CaseResult]) -> float | None:
        if not subset:
            return None
        hits = sum(1 for r in subset if not any(m.startswith(name) for m in r.mismatches))
        return round(hits / len(subset), 4)

    per_field: dict[str, dict[str, float | None]] = {}
    for name in (*EXACT_FIELDS, *NUMERIC_FIELDS):
        scored = [r for r in results if name in r.expected and r.error is None]
        per_field[name] = {
            "all": field_rate(name, scored),
            "gated": field_rate(name, [r for r in scored if r.offline_gap is None]),
        }

    return {
        "provider": settings.llm_provider,
        # Read off the client rather than the settings: the mock and the real clients resolve
        # their own default model names, so the settings do not always hold the one in use.
        "model": getattr(client, "model", "?"),
        "prompt_version": settings.prompt_version,
        "cases": len(results),
        "accuracy": rate(results),
        "accuracy_excluding_offline_gaps": rate(gated),
        "gated_cases": len(gated),
        "offline_gap_cases": len(results) - len(gated),
        "hard_fails": sum(1 for r in results if r.hard_fail),
        "errors": sum(1 for r in results if r.error),
        "by_group": {
            group: {
                "cases": len(subset),
                "accuracy": rate(subset),
                "accuracy_excluding_offline_gaps": rate(
                    [r for r in subset if r.offline_gap is None]
                ),
            }
            for group in ("triage", "edge")
            if (subset := [r for r in results if r.group == group])
        },
        "per_field_accuracy": per_field,
        "latency_ms": {"p50": p50, "p95": p95, "max": max(latencies) if latencies else 0},
        "cost_usd": {
            "total": round(sum(r.cost_usd for r in results), 6),
            "per_case": round(sum(r.cost_usd for r in results) / len(results), 6) if results else 0,
        },
    }


def print_report(summary: dict[str, Any], results: list[CaseResult]) -> None:
    pct = lambda v: "  n/a" if v is None else f"{v * 100:5.1f}%"  # noqa: E731

    print()
    print("=" * 78)
    print(f"  exception-desk eval  ·  {summary['provider']}/{summary['model']}"
          f"  ·  prompt {summary['prompt_version']}")
    print("=" * 78)

    print(f"\n  cases            {summary['cases']}")
    print(f"  accuracy         {pct(summary['accuracy'])}")
    print(f"  hard fails       {summary['hard_fails']}"
          f"   (an invented SKU fails the case outright)")
    if summary["errors"]:
        print(f"  errors           {summary['errors']}")

    print("\n  by group")
    for group, stats in summary["by_group"].items():
        line = (f"    {group:<8} {stats['cases']:>3} cases   "
                f"{pct(stats['accuracy'])}")
        if stats["accuracy_excluding_offline_gaps"] != stats["accuracy"]:
            line += f"   ({pct(stats['accuracy_excluding_offline_gaps'])} excl. gaps)"
        print(line)

    print("\n  per field                      all   gated")
    for name, value in summary["per_field_accuracy"].items():
        print(f"    {name:<24} {pct(value['all'])}  {pct(value['gated'])}")
    print("    (gated excludes the cases the offline provider cannot answer)")

    lat, cost = summary["latency_ms"], summary["cost_usd"]
    print(f"\n  latency          p50 {lat['p50']}ms   p95 {lat['p95']}ms   max {lat['max']}ms")
    print(f"  cost             ${cost['total']:.6f} total   ${cost['per_case']:.6f} per case")

    gaps = [r for r in results if r.offline_gap]
    if gaps:
        print(f"\n  {len(gaps)} case(s) the offline provider structurally cannot answer")
        print("  (excluded from the gate; they are the argument for running --provider live):")
        for r in gaps:
            print(f"    {r.case_id}  {r.offline_gap}")

    failures = [r for r in results if not r.passed and not r.offline_gap]
    if failures:
        print(f"\n  {len(failures)} failure(s) inside the gate")
        for r in failures[:12]:
            print(f"    {r.case_id} ({r.group})")
            if r.error:
                print(f"      error: {r.error}")
            for m in r.mismatches[:3]:
                print(f"      {m}")
        if len(failures) > 12:
            print(f"    ... and {len(failures) - 12} more (see the results file)")
    print()


def git_sha() -> str | None:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True, text=True, timeout=5, check=False,
        )
        return out.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Score the triage pipeline against the golden set")
    parser.add_argument("--fail-under", type=float, default=None, metavar="F",
                        help="exit 1 if accuracy on the gated cases is below F (e.g. 0.85)")
    parser.add_argument("--provider", default=None, help="override LLM_PROVIDER")
    parser.add_argument(
        "--prompt-version", default=None, metavar="V", help="override PROMPT_VERSION"
    )
    parser.add_argument(
        "--concurrency", type=int, default=4, help="cases scored at once (default 4)"
    )
    parser.add_argument("--case", default=None, help="run one case id only")
    parser.add_argument(
        "--ids",
        default=None,
        metavar="A,B,C",
        help=(
            "run only these case ids. A full live run against a local model is hours of "
            "wall-clock, so a representative subset is the practical unit."
        ),
    )
    parser.add_argument("--json", action="store_true", help="print the summary as JSON")
    parser.add_argument("--no-write", action="store_true", help="do not write to evals/results/")
    return parser


async def main_async(args: argparse.Namespace) -> int:
    settings = Settings()
    if args.provider:
        settings.llm_provider = args.provider
    if args.prompt_version:
        settings.prompt_version = args.prompt_version

    client = make_client(settings.llm_provider, settings=settings)
    cases = load_cases()
    if args.case:
        cases = [(g, c) for g, c in cases if c["id"] == args.case]
        if not cases:
            raise SystemExit(f"no such case: {args.case}")

    if args.ids:
        wanted = {i.strip() for i in args.ids.split(",") if i.strip()}
        found = {c["id"] for _, c in cases}
        missing = wanted - found
        if missing:
            raise SystemExit(f"no such case(s): {', '.join(sorted(missing))}")
        cases = [(g, c) for g, c in cases if c["id"] in wanted]

    if settings.llm_provider == "ollama" and args.concurrency > 1:
        # Ollama serves one slot by default, so concurrent cases do not overlap — they queue,
        # and each request's timeout clock runs while it waits. Measured: concurrency 2 turned
        # a 527s success into twelve 22-minute timeouts.
        print(
            f"  warning: LLM_PROVIDER=ollama with --concurrency {args.concurrency}. A local "
            "server usually serialises into one slot, so concurrent cases queue and time out. "
            "Use --concurrency 1 unless OLLAMA_NUM_PARALLEL is raised.",
            file=sys.stderr,
        )

    semaphore = asyncio.Semaphore(max(args.concurrency, 1))
    results = await asyncio.gather(
        *(run_case(c, g, settings, client, semaphore) for g, c in cases)
    )
    results = list(results)

    summary = summarise(results, settings, client)
    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        print_report(summary, results)

    if not args.no_write:
        RESULTS_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        path = RESULTS_DIR / f"{stamp}-{settings.llm_provider}-{settings.prompt_version}.json"
        path.write_text(
            json.dumps(
                {
                    "summary": summary,
                    "git_sha": git_sha(),
                    "ran_at": datetime.now(UTC).isoformat(),
                    "fail_under": args.fail_under,
                    "cases": [asdict(r) for r in results],
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        shown = path.relative_to(Path.cwd()) if path.is_relative_to(Path.cwd()) else path
        print(f"  wrote {shown}\n")

    if args.fail_under is not None:
        # Deliberately the whole set, not the gap-excluded subset. A threshold measured only
        # over the cases the provider can answer is a threshold that can never be the thing
        # that fails, and a gate that cannot fail is decoration.
        score = summary["accuracy"]
        if score is None or score < args.fail_under:
            print(f"  FAIL: {score} < --fail-under {args.fail_under}\n")
            return 1
        print(f"  PASS: {score} >= --fail-under {args.fail_under}\n")
    return 0


def main() -> int:
    return asyncio.run(main_async(build_parser().parse_args()))


if __name__ == "__main__":
    sys.exit(main())
