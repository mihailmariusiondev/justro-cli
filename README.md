# JustRO CLI

Read public records from Romania's court portal. The CLI retrieves known case
references, court hearing calendars and the official codes used by the
service. Case and calendar responses include the source and retrieval time.

## Install

From the checkout on Linux or macOS with Python 3.10 or later:

```sh
python3 -m pip install .
```

With [uv](https://docs.astral.sh/uv/), use `uv tool install .` for an isolated
installation. Run `justro doctor --json` to see the installed version and
`justro selftest` to verify the packaged readers.

## Examples

```sh
justro nomenclator institutii
justro dosar --nr 900001/999/2099 --json
justro sedinte "$HEARING_DAY" --inst "$COURT_CODE" --json
```

The example case reference is invented. Set `HEARING_DAY` to a date in
`YYYY-MM-DD` format and take `COURT_CODE` from the official catalogue.

- `dosar` returns the court, subject, stage, sessions and appeals for a known
  reference. Closed registration or modification windows can also be used for
  court-scoped queries. Use `--split` to subdivide a capped window. The output
  is bounded: `--limit` (default 200; `--all` or `--split` lift the cap) and
  `--fields numar,stadiu` keeps only those keys of each dosar. A capped
  single-day slice stays marked as truncated. `--number` and `--numar` are
  aliases of `--nr`; `--amount`, `--count` and `--max` of `--limit`. A usage
  error names the bad flag and `error.next_step` carries the corrected command.
- `sedinte` returns a court's daily agenda, including panels, times and
  scheduled case references. The service supplies hearing outcomes and
  document metadata where available.
- `nomenclator` reads court, category, stage and document codes from the
  service description (WSDL). The client checks a supplied court code
  against that list.
- `doctor` reads local diagnostics. `selftest` checks all readers against
  synthetic examples. `selftest --live` checks robots.txt and the WSDL with
  GET requests. The optional `--live-soap` adds two SOAP reads using inputs
  supplied through the environment.

The public registry has incomplete coverage, particularly for older records.
An empty result only means the portal returned no matching record.

## Configuration

The official portal publishes an HTTP endpoint. HTTPS returns 525 for its
WSDL, so the client accepts HTTP for robots.txt, WSDL and SOAP requests.
Query parameters and returned records travel without transport encryption. Request starts are spaced by at
least ten seconds. Robots rules and any active cooldown are respected.

The environment variable `JUSTRO_HOME` selects the local state directory
(default `${XDG_DATA_HOME:-~/.local/share}/justro-cli`). It contains raw XML and a SQLite index
with query parameters. `--fresh` ignores cached results. `--max-age` overrides
the default 24-hour age limit.

Copy [config.example](config.example) to
`${XDG_CONFIG_HOME:-~/.config}/justro-cli/config.env` if you want to keep
settings in a file. Source that file from your shell before running the CLI.
For optional live SOAP checks, supply `JUSTRO_PROBE_CASE`,
`JUSTRO_PROBE_COURT` and `JUSTRO_PROBE_DAY` using an available case and a
court and date with a published agenda.

## Output

`--json` emits one schema-version-2 envelope with `ok`, `outcome`,
`exit_code`, `data` and `error`. Record rows carry `source_url`,
`source_op` and `retrieved_utc`. Optional field warnings appear in the
envelope and on stderr. A missing or malformed required field returns
`drift` and names the reader and field.

- 0 — Success, empty result, missing reference or truncated result
- 1 — Local failure
- 2 — Invalid usage
- 3 — Unused for this anonymous service
- 4 — Upstream failure, SOAP fault or response shape change
- 5 — Access block, cooldown or robots refusal

## Command reference

Run `justro COMMAND --help` for flag descriptions.

<!-- cli-help:start -->

```text
usage: justro [-h] [--json] [--fresh] [--max-age MAX_AGE]
       {dosar,sedinte,nomenclator,doctor,selftest} ...
```

**`dosar`**

```text
usage: justro dosar [-h] [--json] [--fresh] [--max-age MAX_AGE] [--nr NR] [--parte PARTE]
       [--obiect OBIECT] [--inst INST] [--from START] [--to STOP] [--modified-from MSTART]
       [--modified-to MSTOP] [--split] [--limit LIMIT] [--all] [--fields A,B]
```

**`sedinte`**

```text
usage: justro sedinte [-h] [--json] [--fresh] [--max-age MAX_AGE] --inst INST [--limit LIMIT] [--all] [--fields A,B]
       day
```

**`nomenclator`**

```text
usage: justro nomenclator [-h] [--json] [--fresh] [--max-age MAX_AGE]
       [{institutii,categorii,stadii,documente}]
```

**`doctor`**

```text
usage: justro doctor [-h] [--json] [--fresh] [--max-age MAX_AGE] [--live]
```

**`selftest`**

```text
usage: justro selftest [-h] [--json] [--fresh] [--max-age MAX_AGE] [--live] [--live-soap]
```

<!-- cli-help:end -->

## Development

```sh
uv sync --locked
uv run --locked pytest
uv run --locked python scripts/command-inventory.py --check
```

Update the command reference with
`uv run --locked python scripts/command-inventory.py`. The tests disable
sockets and use invented records.

See the [changelog](CHANGELOG.md), [MIT license](LICENSE) and
[security reporting instructions](SECURITY.md).
