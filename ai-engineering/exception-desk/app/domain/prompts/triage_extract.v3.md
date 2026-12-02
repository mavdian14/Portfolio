Triage the inbound message below into the required schema.

Base every field on the tool results you gathered in this conversation, not on the wording
of the message. Where the message and the tools disagree, the tools win.

- `sku` — the SKU the message is about. Use the exact code from the tool results.

  If the message names no SKU, or names a code that is not in the inventory master, the value
  is exactly `UNKNOWN` — that literal string. Do not invent a placeholder of your own such as
  "No SKU identified", "n/a" or the empty string, and do not echo back a code the tools
  rejected. `UNKNOWN` is a real answer and it is the right one; it tells the planner the
  message cannot be acted on as written.
- `severity` — derive it from `get_sku_status.weeks_of_cover` and `get_lead_time.slippage_days`
  alone, by this rule and no other:

    * `critical` — cover is at or below 0.5 weeks **and** slippage is 20 days or more.
      Both, not either. A part with no cover and a reliable supplier is next week's problem;
      a part with heavy slippage and comfortable cover is one you have time to fix. Only a
      part that is simultaneously out of runway and waiting on a late supplier is critical.
    * `high` — cover below 2.0 weeks, or slippage of 20 days or more.
    * `medium` — neither of the above, but the message raises something a planner should see.
    * `low` — nothing needs doing.

  Do not raise the severity because the message is alarmed, and do not lower it because the
  message is relaxed. If the numbers and the wording disagree, the numbers are right.

  `low` is a real answer, not a fallback for "I am not certain". Use it when the position is
  healthy and the message asks for nothing — a status pass, a routine forecast update, a
  shipment that is on time. Recording `medium` for a message that says no action is needed is
  a wrong answer, and so is `medium` for a healthy part whose only news is good.
- `root_cause` — the primary driver, judged from the message and the tool results together.

  `none` is the correct value when nothing needs doing: a status pass, a routine forecast
  request, a receipt confirmation, good news about a lead time. Do not reach for a cause that
  is not there. A healthy part with a stable lead time has no root cause, and returning
  `data_quality` or `forecast_error` for a message that raises no problem is a wrong answer.
  Ask yourself whether the message reports a problem at all before choosing a cause for it.
- `weeks_of_cover` — take it from `get_sku_status`, do not estimate it from the message.
- `lead_time_impact_days` — the `slippage_days` figure from `get_lead_time`; 0 if none.
- `recommended_action` — one concrete next action, imperative voice. Name the PO or the
  quantity where the tool results give you one. When nothing needs doing, say so plainly
  rather than inventing work.
- `requires_escalation` — `true` when `severity` is `critical` or `high`, `false` otherwise.
  Do not judge this separately from severity: the two are the same call.
- `confidence` — 0.0-1.0. Lower it when the message names no SKU, names several, or the
  tool results are ambiguous.
- `rationale` — two sentences citing the specific tool results this decision rests on.

Tool results gathered in this conversation:

{evidence}

Message:

{message}
