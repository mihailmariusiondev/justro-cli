---
name: justro-cli
description: Read known Romanian court case records, daily hearing calendars and official codes from the public court portal.
---

# JustRO CLI

Check `command -v justro`. Install from the checkout with `uv tool install .`
if needed. Start with `justro doctor --json` and read each command's help.

- Take a court code from `justro nomenclator institutii`. The catalogue also
  provides category, stage and document codes.
- Read a known reference with `justro dosar --nr "$CASE_REFERENCE" --json`.
  Use `--inst` to scope the request to one court.
- Read a hearing calendar with `justro sedinte "$HEARING_DAY" --inst "$COURT_CODE" --json`.
- Use the returned `source_url`, `source_op` and `retrieved_utc` when citing
  a record. Report an empty result as absent from the returned records.
- Run `justro selftest` offline or `justro selftest --live` for live GET
  checks. Exit 5 means the service refused the request or the cooldown is
  active. Check offline doctor and stop until the cooldown expires.
