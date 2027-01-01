# Changelog

## Unreleased

- `cli-session` 0.2.0: every request is added to the count the site tools share.
- A damaged request clock (empty, not a number, `NaN`, infinite or in the future) counts as a request just now: the run waits its normal pause and writes a good one, and `doctor` works (both ended in an error).
- A cool-down file whose `until` is 0 has ended (it counted as a block).
- A damaged cool-down file counts as a block (exit 5, with a new cool-down of six hours), and `doctor` reports it; both ended in exit 1 and an end time of `NaN` read as no block.
- A catalogue name typed in full matches its own entry when the portal lost its diacritics to `?` (it was refused as ambiguous).
- `lege-get` refuses `--base` together with `--at` (exit 2): it could return the base text labelled with a later version's date.
- `--fields` works without `--json`: one line per row, the values in the order asked for (it ended in a `KeyError`).
- A block that says `Retry-After: 0` (or a date already past) still starts a cool-down of one minute at least (it was none).
- Hearings, parties, appeals or listed cases that cannot be read are `drift` (exit 4); the case came back with an empty list and exit 0.
- `dosar --split` warns when one day alone reaches the 1000 rows of the service, which cannot be split further.
- Every read says `cache_hit`. With `--json` field warnings go only into the envelope. `lege-get --out` takes a relative path. Usage errors print the next step in text mode too.

- Every list carries `truncated` and `next_cursor` (`sedinte`, `nomenclator`, `lege-latest`, `lege-links` and `lege-nomenclator` did not).
- `dosar --split` no longer skips days when the request budget ends on a one-day window: `next_cursor` is that day, and `--cursor` takes the last day of the window too. It is `null` when `--limit` cut rows already read.
- A 403, 429 or challenge whose body is cut half-way starts the cool-down at once (it was retried).
- `lege-search` whose total needs more pages but whose page has no next link is `drift` (exit 4), not a complete answer.
- The "Did you mean" of a usage error comes from `cli-session` and only corrects one slip (one letter added, missing or changed, or two neighbours swapped).

- `lege-search` with a total above 0 and no readable row is `drift` (exit 4), not `empty`. A `--limit` that cuts a result page no longer gives a `next_cursor`, which returned the same page for ever.
- A cut answer says so. `lege-get --text` over `--max-chars` adds `truncated` and a `note` with the total length and how to get the rest, and prints that note on stderr; text mode ends with a `TRUNCATED` line for cut texts and cut lists.

- Live requests are refused outside a mise install (`cli-session`'s installed-copy check runs in the pacing step before every request, both hosts). Requires Python 3.11; new dependency `cli-session`.

- `lege-get` follows an act whose body is only a link to the act holding its text (a law that publishes a code, such as Legea 227/2015 and the Codul fiscal): it returned the header alone. The answer is the linked act's, with `followed_from`.
- Request budget per run (CLI contract rule 16): 20 requests, 200 with `--all`, then stop with `next_cursor` and `truncated`. `dosar --split` returns the start of the first window not read and resumes with `--cursor`; `lege-search` returns the next result page. Both take `--dry-run`, which prints the estimated request count.
- `lege-search` asks for the site's own 10 acts per page (it used 50 per page above `--limit 10`); `--all` no longer stops at 100 pages but at the request budget.
- Add the legislation portal (legislatie.just.ro): `lege-search`, `lege-get`, `lege-links`, `lege-nomenclator`, `lege-latest`, with its own cool-down and robots cache. Add `docs/COVERAGE.md`.
- Use synthetic identifiers in examples and tests. Generate the README command reference from CLI help.
- The state directory follows `$XDG_DATA_HOME` (same default as before).
- Close SQLite connections when diagnostics and CLI commands finish.

- Add offline and GET-only live selftests. Use `selftest --live --live-soap` for caller-configured case and agenda SOAP reads.
- Validate case, agenda and catalogue responses on use, including cache hits. Report required-field drift as exit 4, with the reader and field in selftest rows. Emit warnings for missing, null, empty or malformed optional fields on stderr and in JSON.
- Space request starts at least ten seconds apart and distinguish robots.txt refusals from rate-limit cooldowns.
- Breaking change: removed the duplicate `institutii` command. Use `nomenclator institutii`.

## 2.1.0 (2026-11-29)

- `--inst` help states the court enum format with examples; `--obiect`, `--to` and `--modified-to` have help text.
- Release files: MIT `LICENSE`, `SECURITY.md`, this changelog, and licence in `pyproject.toml`.

## 2

- Read-only client with the JSON envelope (schema 2), documented exit codes, offline `doctor`, cool-down on 403/429/challenges and an offline test suite. Earlier history is in git.
