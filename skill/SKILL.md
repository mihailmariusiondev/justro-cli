---
name: justro-cli
description: "Use for any Romanian court-case lookup on portalquery.just.ro (a case by number or party name, hearing calendars by court and day: dosar, ședințe, instanță) and for any Romanian law lookup on legislatie.just.ro (find an act, read its text or the version in force on a date, what amends it: lege, ordonanță, hotărâre, cod, legislație consolidată). The justro CLI does it with no browser, so never open portal.just.ro or legislatie.just.ro in Chrome."
---

# JustRO CLI

Check `command -v justro`. Install from the checkout with `uv tool install .`
if needed. Start with `justro doctor --json` and read each command's help.

- Take a court code from `justro nomenclator institutii`. The catalogue also
  provides category, stage and document codes.
- Read a known reference with `justro dosar --nr "$CASE_REFERENCE" --json`.
  Use `--inst` to scope the request to one court.
- Read a hearing calendar with `justro sedinte "$HEARING_DAY" --inst "$COURT_CODE" --json`.
- Find a law with `justro lege-search --type LEGE --number 286/2009 --json`
  (also `--title`, `--text` with `--and`/`--or`, `--in-force-on`, `--issuer`;
  names or ids from `justro lege-nomenclator types|publications|issuers`).
  Read it with `justro lege-get ACT_ID --text --json`: `--at YYYY-MM-DD` gives
  the consolidated version in force that day, `--out FILE` saves the whole
  text; when `points_to` is set, read that id (a law that publishes a code).
  `justro lege-links ACT_ID` lists amendments and references, `lege-latest`
  the newest Monitorul Oficial acts. The text is informative; only the printed
  Monitorul Oficial is authentic.
- Use the returned `source_url`, `source_op` and `retrieved_utc` when citing
  a record. Report an empty result as absent from the returned records.
- Run `justro selftest` offline or `justro selftest --live` for live GET
  checks. Exit 5 means the service refused the request or the cooldown is
  active. Check offline doctor and stop until the cooldown expires.

## Traps

- Pipes: `set -o pipefail` first, or the exit code you see is the pipe's, not the CLI's. Never `| head -c N` on JSON (it cuts the envelope mid-object): use `--json | jq '...'` or the limit flag (`--limit N`).
- Exit codes: 0 ok, 1 local failure, 2 usage, 4 upstream failed (network, 5xx, SOAP fault) or an act id that does not exist (`not_found`), 5 blocked or cool-down (stop); 3 is not used. Read `ok`, `outcome`, `exit_code` and the `next_step` hint of the JSON envelope, not the message text.
- The case reference is `justro dosar --nr 123/45/2024 --json` (`--number`/`--numar` also work); other filters: `--parte`, `--obiect`, `--inst`, `--from`/`--to`. Hearings: `justro sedinte 2026-01-15 --inst COURT_CODE --json`. 1000 or more hits are truncated by the service: add `--split`. Output is capped at 200 rows unless `--all`/`--split`; `--fields numar,stadiu` trims each row. A run sends at most 20 requests (200 with `--all`) and then returns `next_cursor`: pass it back as `--cursor` to carry on (`--split`: a start date; `lege-search`: a result page, 10 acts each); `--dry-run` prints the request estimate and sends nothing. A wrong flag exits 2 with the corrected command in `error.next_step`.
