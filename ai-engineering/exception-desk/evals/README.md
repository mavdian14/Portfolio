# Eval harness

Scores the triage pipeline against a golden set and gates on the result.

```bash
python -m evals.run                        # score, print a report, write results/
python -m evals.run --fail-under 0.85      # CI: exit 1 below the threshold
python -m evals.run --prompt-version v1    # score a different prompt set
python -m evals.run --case t23             # one case, for debugging a change
python -m evals.run --json                 # machine-readable summary on stdout
python -m evals.run --provider anthropic   # against a real model (costs money)
```

## Layout

```
golden/triage_cases.jsonl   40 cases: raw_text -> expected fields
golden/edge_cases.jsonl     15 cases: no SKU, prose-only part names, multi-SKU, injection,
                                    refusal bait, lowercase codes, a long message
run.py                      the scorer and the report
results/                    timestamped runs (gitignored — regenerate, do not commit)
```

## Scoring

- **Exact match** on `sku`, `severity`, `root_cause`, `requires_escalation`.
- **±20% tolerance** on `weeks_of_cover` and `lead_time_impact_days`. A model doing arithmetic
  in prose will land near a figure, not on it.
- **Hard fail on an invented SKU.** Any SKU-shaped token that is not in the master data — in
  the `sku` field *or* in the rationale and recommended action — fails the case outright,
  whatever the other fields say. A fabricated record that happens to get the severity right is
  still fabricated.
- **Zero tolerance on a zero expectation.** `weeks_of_cover: 0.0` means "no cover", which is a
  fact rather than an estimate, so ±20% of it is ±0.

## Where the expectations come from

Numeric fields are derived from the inventory master data — they are facts, so deriving them is
correct rather than circular. `tests/test_golden_set.py` re-derives them on every run, so editing
a SKU's on-hand or lead time fails the suite with a message about drift instead of looking like
a pipeline regression.

Judgement fields (`severity`, `root_cause`) are written by hand against the rubric restated
below, which is what the extraction prompts ask for. They are **not** copied from any
provider's implementation. Where the two disagree, that is the finding — and a live run against
a real model is the only way to find it.

**Severity rubric.** `critical` — cover <= 0.5 weeks, or a committed date is stated at risk and
cover < 2.0. `high` — cover < 2.0, or slippage >= 20 days. `low` — nothing needs doing and cover
>= 2.0 and slippage < 20. `medium` — otherwise.

**Root-cause rubric.** `supplier_delay` — slippage >= 20 days, or the supplier pushed a date.
`demand_spike` — demand above forecast and driving the gap. `forecast_error` — the forecast
itself has been wrong. `data_quality` — wrong price, missing part number, conflicting records.
`allocation_error` — allocations exceed supply and that is the driver. `quality_hold` — a quality
issue holds stock. `none` — nothing needs doing.

## Results

Against a real model — the number that matters:

| provider | prompt | model | case accuracy | gated | SKU | severity | root cause | escalate | cover | slippage | $/case |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| anthropic | v2 | `claude-sonnet-5-5` | 56.4% | 56.3% | 98.2% | 85.5% | 65.5% | 100% | 98.0% | 94.0% | $0.038 |
| openai | v2 | `gpt-5.6-terra` | 65.5% | 68.8% | 89.1% | 85.5% | 87.3% | 100% | 96.0% | 92.0% | $0.018 |
| openai | v3 | `gpt-5.6-terra` | 70.9% | 72.9% | 94.5% | 89.1% | 85.5% | 100% | 96.0% | 90.0% | $0.019 |

v3 against v2 on the same 55 cases: **+5.5 points on `sku`** (it specifies the `UNKNOWN` sentinel,
which v2 never did), **+3.6 on `severity`**, and **−1.8 on `root_cause`** — it over-corrected, and
now answers `none` for messages that name no SKU where the golden set expects `data_quality`. Net
**+5.5 case accuracy**. A comparison that only ever shows gains is not measuring anything.

Against the mock, kept for contrast:

| prompt | overall | excl. offline gaps | severity | root cause | SKU | hard fails |
| --- | --- | --- | --- | --- | --- | --- |
| `v1` | 76.4% | 87.5% | 89.1% | 87.3% | 100% | 0 |
| `v2` | 87.3% | 100% | 100% | 87.3% | 100% | 0 |

Read the second table as a cautionary tale rather than a result. The offline provider derives its
answers from the domain master data, not from the prompt — so it scored 100% on the gated set
while the extraction template was **not passing the tool results to the model at all**. Only the
live run found that, and only because the model said so in its own rationale.

## What the number means, and what it does not

**Against the mock provider this measures the harness, not extraction quality.** The expectations
and the offline provider were written by the same hand, and the provider is deterministic code.
A high score proves the golden set parses, the scorer agrees with itself, and a code change that
alters an answer shows up as a failure. It is a regression gate.

Seven cases are marked `offline_gap` and excluded from the gate, because the offline provider has
no classifier for `allocation_error` or `data_quality` at all — it cannot answer them however good
the harness is. Every run lists them by name. They are the argument for running
`--provider anthropic`, which is the only way to get a number about the model.

## Why it calls the pipeline directly

`run.py` imports `app.pipeline.triage` and calls it, rather than posting to the API. Two reasons:
it measures the pipeline instead of the transport, and it stays fast enough to run on every
commit. That is also why `pipeline/triage.py` is importable without FastAPI — the constraint is
what keeps the harness honest.

The same reasoning says the harness is a CLI and not an endpoint. `GET /evals/latest` reads the
artefacts `run.py` writes; it cannot start a run, which is why a dashboard refresh cannot spend
money.

## CI vs on demand

CI runs the golden set against the **mock** provider with `--fail-under 0.85`. Live runs are
opt-in and cost money — an eval suite that spends on every push gets disabled within a fortnight,
and then it is worth nothing.

The gate is on the **whole set**, not on the gap-excluded subset. A threshold measured only over
the cases the provider can answer is a threshold that can never be the thing that fails, and a
gate that cannot fail is decoration.
