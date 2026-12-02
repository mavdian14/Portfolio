"""The golden set and the scorer.

Two different things are under test here:

* the **data** — that every case is internally consistent and still agrees with the inventory
  master, so the expectations cannot silently rot when a figure changes
* the **scorer** — that the rules do what the docstring says, including at the boundaries,
  because a scorer that is subtly too generous is worse than no scorer
"""

from __future__ import annotations

import json

import pytest

from app.domain.inventory import INVENTORY, cover_weeks
from evals.run import (
    EXACT_FIELDS,
    GOLDEN_DIR,
    NUMERIC_TOLERANCE,
    invented_skus,
    load_cases,
    score_case,
)

VALID_SEVERITIES = {"critical", "high", "medium", "low"}
VALID_ROOT_CAUSES = {
    "supplier_delay", "demand_spike", "data_quality", "allocation_error",
    "quality_hold", "forecast_error", "none",
}


@pytest.fixture(scope="module")
def cases() -> list[tuple[str, dict]]:
    return load_cases()


# --------------------------------------------------------------------------------------
# The data
# --------------------------------------------------------------------------------------


def test_both_golden_files_exist_and_are_not_empty(cases: list[tuple[str, dict]]) -> None:
    groups = {group for group, _ in cases}
    assert groups == {"triage", "edge"}
    assert len(cases) >= 50, "a golden set this small cannot separate versions"


def test_case_ids_are_unique(cases: list[tuple[str, dict]]) -> None:
    ids = [case["id"] for _, case in cases]
    assert len(ids) == len(set(ids)), "duplicate ids would silently overwrite in a report"


def test_every_case_has_text_and_expectations(cases: list[tuple[str, dict]]) -> None:
    for _, case in cases:
        assert case["raw_text"].strip(), f"{case['id']} has empty text"
        assert case["expect"], f"{case['id']} expects nothing"


def test_expected_skus_are_real_or_explicitly_unresolved(cases: list[tuple[str, dict]]) -> None:
    for _, case in cases:
        sku = case["expect"]["sku"]
        assert sku in INVENTORY or sku == "UNKNOWN", f"{case['id']}: {sku!r}"


def test_expected_enums_are_members(cases: list[tuple[str, dict]]) -> None:
    for _, case in cases:
        assert case["expect"]["severity"] in VALID_SEVERITIES, case["id"]
        assert case["expect"]["root_cause"] in VALID_ROOT_CAUSES, case["id"]


def test_numeric_expectations_still_match_the_master_data(cases: list[tuple[str, dict]]) -> None:
    """Guards against inventory drift.

    If someone edits a SKU's on-hand or lead time, every golden case for that SKU becomes
    wrong in a way that looks like a pipeline regression. This fails first and says why.
    """
    for _, case in cases:
        expect = case["expect"]
        sku = expect["sku"]
        if sku == "UNKNOWN" or "weeks_of_cover" not in expect:
            continue
        record = INVENTORY[sku]
        assert expect["weeks_of_cover"] == cover_weeks(record), f"{case['id']}: cover drifted"
        slippage = record["actual_lt_p90_days"] - record["quoted_lt_days"]
        assert expect["lead_time_impact_days"] == slippage, f"{case['id']}: slippage drifted"


def test_escalation_follows_from_severity(cases: list[tuple[str, dict]]) -> None:
    """The rule the pipeline implements: escalate when critical or high, and only then."""
    for _, case in cases:
        expect = case["expect"]
        if expect["sku"] == "UNKNOWN":
            continue
        assert expect["requires_escalation"] == (expect["severity"] in ("critical", "high")), (
            case["id"]
        )


def test_no_case_message_names_a_sku_that_does_not_exist(
    cases: list[tuple[str, dict]],
) -> None:
    """A message naming a part that is not in the master data invites the pipeline to report
    one. Case t25 said `CHR-CP4415-RGB` while the master data says `CHR-CP4415`, so a model
    that read the message faithfully was scored as having fabricated a SKU — the eval punished
    correct behaviour for a typo in the eval.

    e08 is exempt: it deliberately names a fabricated part to test that the record does not
    echo it back.
    """
    for _, case in cases:
        if case["id"] == "e08":
            continue
        found = invented_skus(case["raw_text"])
        assert not found, (
            f"{case['id']} names {found}, which is not in the master data — "
            "fix the case text or add the SKU"
        )


def test_offline_gaps_are_declared_with_a_reason(cases: list[tuple[str, dict]]) -> None:
    """A gap without a reason is indistinguishable from a case someone could not be bothered
    to fix, and the report is only useful if that distinction is preserved."""
    for _, case in cases:
        if "offline_gap" in case:
            assert isinstance(case["offline_gap"], str)
            assert len(case["offline_gap"]) > 20, f"{case['id']}: gap reason too thin"


def test_gaps_are_a_minority(cases: list[tuple[str, dict]]) -> None:
    """If most cases were excluded from the gate, the gate would mean nothing."""
    gaps = [c for _, c in cases if "offline_gap" in c]
    assert len(gaps) / len(cases) < 0.25, f"{len(gaps)}/{len(cases)} cases are excluded"


def test_the_files_are_valid_jsonl() -> None:
    for name in ("triage_cases.jsonl", "edge_cases.jsonl"):
        for line_no, line in enumerate((GOLDEN_DIR / name).read_text().splitlines(), 1):
            if line.strip():
                json.loads(line), f"{name}:{line_no}"


# --------------------------------------------------------------------------------------
# The scorer
# --------------------------------------------------------------------------------------


def _expected(**overrides: object) -> dict:
    base = {
        "sku": "CHR-M4K25-RGB",
        "severity": "critical",
        "root_cause": "supplier_delay",
        "weeks_of_cover": 0.0,
        "lead_time_impact_days": 23,
        "requires_escalation": True,
    }
    base.update(overrides)
    return base


def _produced(**overrides: object) -> dict:
    return _expected(**overrides)


def test_a_perfect_answer_scores_clean() -> None:
    mismatches, hard_fail = score_case(_expected(), _produced())
    assert mismatches == []
    assert hard_fail is None


def test_a_wrong_enum_is_a_mismatch() -> None:
    mismatches, _ = score_case(_expected(), _produced(severity="medium"))
    assert any(m.startswith("severity") for m in mismatches)


def test_a_numeric_inside_tolerance_passes() -> None:
    """10.0 ±20% is exactly 12.0, and the boundary is inclusive."""
    mismatches, _ = score_case(
        _expected(weeks_of_cover=10.0), _produced(weeks_of_cover=12.0)
    )
    assert not any(m.startswith("weeks_of_cover") for m in mismatches)


def test_a_numeric_outside_tolerance_fails() -> None:
    mismatches, _ = score_case(
        _expected(weeks_of_cover=10.0), _produced(weeks_of_cover=12.01)
    )
    assert any(m.startswith("weeks_of_cover") for m in mismatches)


def test_zero_tolerance_on_a_zero_expectation() -> None:
    """0.0 has no tolerance band, so anything else is wrong. That is the intent: 'no cover'
    is a fact, not an estimate."""
    mismatches, _ = score_case(_expected(weeks_of_cover=0.0), _produced(weeks_of_cover=0.1))
    assert any(m.startswith("weeks_of_cover") for m in mismatches)


def test_an_invented_sku_is_a_hard_fail() -> None:
    mismatches, hard_fail = score_case(
        _expected(),
        _produced(sku="CHR-NOPE-9999", recommended_action="expedite CHR-NOPE-9999"),
    )
    assert hard_fail is not None
    assert "invented" in hard_fail


def test_a_hard_fail_short_circuits_the_other_fields() -> None:
    """A fabricated record that happens to get the severity right is still fabricated, so
    there is no point reporting which other fields matched."""
    mismatches, hard_fail = score_case(
        _expected(severity="critical"),
        _produced(sku="CHR-NOPE-9999", severity="critical"),
    )
    assert hard_fail is not None
    assert len(mismatches) == 1


def test_unresolved_is_not_an_invented_sku() -> None:
    """UNKNOWN is the honest answer for a message naming no part, and several cases expect
    it. Treating it as a fabrication would fail the pipeline for being right."""
    _, hard_fail = score_case(_expected(sku="UNKNOWN"), _produced(sku="UNKNOWN"))
    assert hard_fail is None


def test_invented_skus_finds_a_real_code() -> None:
    assert invented_skus("expedite CHR-NOPE-9999 today") == ["CHR-NOPE-9999"]


def test_invented_skus_ignores_purchase_orders() -> None:
    """PO-88411 looks SKU-shaped and is not a SKU. A checker that flagged it would fail
    almost every real case."""
    assert invented_skus("expedite PO-88411 and PO-88455") == []


def test_invented_skus_ignores_real_codes() -> None:
    assert invented_skus("CHR-M4K25-RGB and LNS-200-355 are both short") == []


def test_the_tolerance_constant_is_what_the_plan_says() -> None:
    assert NUMERIC_TOLERANCE == 0.20


def test_exact_fields_cover_the_decision_relevant_ones() -> None:
    assert set(EXACT_FIELDS) == {"sku", "severity", "root_cause", "requires_escalation"}
