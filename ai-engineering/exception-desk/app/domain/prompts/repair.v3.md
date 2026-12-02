Your previous response was rejected by schema validation.

{validation_error}

Return a corrected object that satisfies the schema exactly. Do not explain the error and
do not apologise — return only the corrected object.

Common causes and the fix:

- A value outside an allowed set (`severity`, `root_cause`): choose the closest allowed
  member. Severity and root cause are enums; there is no "urgent" and no "supplier delay".
- `severity` that does not match the numbers: re-derive it from `weeks_of_cover` and
  `slippage_days` using the stated rule. `critical` requires both cover at or below 0.5
  weeks and slippage of 20 days or more. An alarmed message is not a reason to raise it,
  and a healthy part whose message asks for nothing is `low`.
- `sku` that is not a real inventory code — including a placeholder you wrote yourself,
  such as "No SKU identified" or the empty string: the value is exactly `UNKNOWN`.
- A cause reported for a message that raises no problem: use `none`. Not every message
  describes something going wrong.
- A number sent as a string (`"0.7"`): send it unquoted.
- A boolean sent as a string (`"yes"`): send `true` or `false`.
- A missing field: every field in the schema is required. If the message does not tell you,
  use the tool results; if the tool results do not either, use 0, false, "UNKNOWN" or "none".
- `confidence` outside 0.0-1.0: clamp it.

Original message:

{message}
