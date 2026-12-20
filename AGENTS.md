# justro-cli
Read-only client for the Romanian court portal's public SOAP service (case records, hearing calendars, official catalogue) and for the legislation portal legislatie.just.ro (act search, text, consolidated versions, amendments).
Skill: `skill/SKILL.md`

## Commands
| Task | Command |
|------|---------|
| Test | `uv sync --locked --python 3.12 && uv run --locked pytest` |
| Test one | `uv run --locked pytest tests/test_justro.py -k <name>` |
| README command table | `uv run --locked python scripts/command-inventory.py` (`--check` is what CI runs) |
| Build | `uv build` |

## Runtime
- `uv`, Python >=3.11; dependencies `requests`, `jsonschema`, `cli-session` (only its installed-copy check: live requests are refused outside a mise install). `justro` is a symlink to `justro.py`; `justro_lege.py` holds the legislation-portal readers (it borrows pacing, cool-down and cache from `justro.py`).

## Gotchas
- Tests run with sockets disabled (`--disable-socket`) on invented fixtures in `tests/fixtures/`.
- No config file and no credentials. `JUSTRO_HOME` (default `${XDG_DATA_HOME:-~/.local/share}/justro-cli`) is the cache and state directory. `config.example` is a template to source in the shell, not read by the code.
- `selftest --live --live-soap` reads `JUSTRO_PROBE_CASE`, `JUSTRO_PROBE_COURT`, `JUSTRO_PROBE_DAY` from the environment; real case data stays out of the repo.
- `--live` commands hit the real portal: by hand or a scheduled health probe only. Exit 5 means blocked, stop and honor the cooldown. The legislation portal has its own cooldown file; `lege-*` commands hit the real site (paced, ten seconds apart): run them by hand.
- `portal.just.ro` (the court web UI) is browser-only and not read here. Features it adds over the SOAP service cannot be inventoried: see `docs/COVERAGE.md`.
