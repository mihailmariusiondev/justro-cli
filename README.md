# JustRO CLI

Read public records from Romania's court portal and legislation portal. The
CLI retrieves known case references, court hearing calendars and the official
codes used by the court service (`portalquery.just.ro`), and searches and reads
the laws, decisions and orders of the legislation portal (`legislatie.just.ro`):
text, consolidated versions at a date, amendments and references. Responses
include the source and retrieval time. [docs/COVERAGE.md](docs/COVERAGE.md)
lists every site feature and the command that covers it.

## Install

From the checkout on Linux or macOS with Python 3.11 or later:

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
justro lege-search --type LEGE --number 287/2009 --json
justro lege-get "$ACT_ID" --at 2024-01-01 --text --json
justro lege-links "$ACT_ID" --kind suferite --json
```

The example case reference is invented. Set `HEARING_DAY` to a date in
`YYYY-MM-DD` format and take `COURT_CODE` from the official catalogue.

- `dosar` returns the court, subject, stage, sessions and appeals for a known
  reference. Closed registration or modification windows can also be used for
  court-scoped queries. Use `--split` to subdivide a capped window; each
  halving is one more request, so a run stops after 20 requests (200 with
  `--all`) and returns `next_cursor`, the start date of the first window not
  read: pass it back as `--cursor` with the same dates to carry on (windows
  already read come from the cache; a resumed run re-halves from the cursor, so a day
  read half-way is read again). Resume without `--fresh`: it would spend the budget on
  the windows already read. It is null when `--limit` cut rows
  already read: raise the limit.
  `--dry-run` prints the estimated request count and sends nothing. The output
  is bounded: `--limit` (default 200; `--all` or `--split` lift the cap) and
  `--fields numar,stadiu` keeps only those keys of each dosar. A capped
  single-day slice stays marked as truncated, with a warning that names the day. `--number` and `--numar` are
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

- `lege-search` queries the legislation portal's advanced search: `--title`,
  `--text` with `--and`/`--or` terms (wildcards `*` and `?`), `--type`,
  `--number N` or `N/YYYY`, signing dates (`--issued-from/--issued-to`),
  `--published-in`, `--published-number`, publication dates, `--in-force-on`
  and `--issuer`. Types, publications and issuers are given as ids or names
  (`lege-nomenclator types|publications|issuers` lists them; an ambiguous name
  exits 2 with the ids). It returns the site's own 10 acts per page, one
  request each (`--limit`, default 50; `--fields`), with `total`, `truncated`
  and `next_cursor` (the next result page; null when `--limit` cut a page: raise
  it). A run sends at most 20 requests, or
  200 with `--all`; carry on with `--cursor`. `--dry-run` prints the estimated
  request count. `--issuer` and the publication
  filters also cover the site's "other acts by this issuer / from this
  publication" lists.
- `lege-get ID` reads one act: title, issuer, publication, the consolidation
  history (`versions`, each with its own id), and with `--text` the text
  (cut at `--max-chars`, default 20000, and then marked `TRUNCATED` on stdout
  and stderr, `truncated` and `note` in JSON; `--max-chars 0` returns the whole
  text, `--out FILE` saves it).
  `--at YYYY-MM-DD` opens the version in force on that day; `--base` the form
  as first published. A law that only links to the act holding its text (a law
  that publishes a code) is followed to that act: the answer is the code's
  own, with `id` of the act read and `followed_from` the id asked for.
  `points_to` names the other acts a short body mentions.
- `lege-links ID` lists the portal's "fisa act": `suferite` (amended by),
  `induse` (amends), `refera` (refers to) and `referit` (referred by), each row
  with the article, the relation and the other act's id; `--kind` picks one,
  `--section "ART. 35"` filters rows. Use the base act id from `lege-search`.
- `lege-latest` lists the newest acts in Monitorul Oficial and the main codes
  shown on the portal's home page.

The legislation text is the portal's informative version; only the printed
Monitorul Oficial is authentic (the portal's terms say so).

The public registry has incomplete coverage, particularly for older records.
An empty result only means the portal returned no matching record.

## Configuration

The official portal publishes an HTTP endpoint. HTTPS returns 525 for its
WSDL, so the client accepts HTTP for robots.txt, WSDL and SOAP requests.
Query parameters and returned records travel without transport encryption. Request starts are spaced by at
least ten seconds. Robots rules and any active cooldown are respected.

The legislation portal is read over HTTPS, one request at a time on the same
ten-second clock as the court service, with its own robots.txt cache
(`robots-legislatie.txt`; the site answers a missing robots.txt with a redirect,
read as no rules) and its own cool-down file (`cooldown-legislatie.json`): a
block on one portal does not stop the other.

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
envelope with `--json`, on stderr without it. `cache_hit` says whether the whole answer came
from the cache. A list (`parti`, `sedinte`, `caiAtac`, `dosare`) that cannot be read, or a missing or malformed required field returns
`drift` and names the reader and field.

- 0 — Success, empty result, missing reference or truncated result
- 1 — Local failure
- 2 — Invalid usage
- 3 — Unused for this anonymous service
- 4 — Upstream failure, SOAP fault, response shape change, or an act id the legislation portal does not have
- 5 — Access block, cooldown or robots refusal

## Command reference

Run `justro COMMAND --help` for flag descriptions.

<!-- cli-help:start -->

```text
usage: justro [-h] [--json] [--fresh] [--max-age MAX_AGE]
       {dosar,sedinte,nomenclator,lege-search,lege-get,lege-links,lege-nomenclator,lege-latest,doctor,selftest}
       ...
```

**`dosar`**

```text
usage: justro dosar [-h] [--json] [--fresh] [--max-age MAX_AGE] [--nr NR] [--parte PARTE]
       [--obiect OBIECT] [--inst INST] [--from START] [--to STOP] [--modified-from MSTART]
       [--modified-to MSTOP] [--split] [--limit LIMIT] [--all] [--cursor CURSOR] [--dry-run]
       [--fields A,B]
```

**`sedinte`**

```text
usage: justro sedinte [-h] [--json] [--fresh] [--max-age MAX_AGE] --inst INST [--limit LIMIT]
       [--all] [--fields A,B] day
```

**`nomenclator`**

```text
usage: justro nomenclator [-h] [--json] [--fresh] [--max-age MAX_AGE]
       [{institutii,categorii,stadii,documente}]
```

**`lege-search`**

```text
usage: justro lege-search [-h] [--json] [--fresh] [--max-age MAX_AGE] [--title TITLE] [--text
       TEXT] [--and TERM] [--or TERM] [--type TYPE] [--number NUMBER] [--issued-from
       ISSUED_FROM] [--issued-to ISSUED_TO] [--published-in PUBLISHED_IN] [--published-number
       PUBLISHED_NUMBER] [--published-from PUBLISHED_FROM] [--published-to PUBLISHED_TO]
       [--in-force-on IN_FORCE_ON] [--issuer ISSUER] [--limit LIMIT] [--all] [--cursor CURSOR]
       [--dry-run] [--fields A,B]
```

**`lege-get`**

```text
usage: justro lege-get [-h] [--json] [--fresh] [--max-age MAX_AGE] [--at AT] [--base] [--text]
       [--max-chars MAX_CHARS] [--out OUT] id
```

**`lege-links`**

```text
usage: justro lege-links [-h] [--json] [--fresh] [--max-age MAX_AGE] [--kind
       {suferite,induse,refera,referit}] [--section SECTION] id
```

**`lege-nomenclator`**

```text
usage: justro lege-nomenclator [-h] [--json] [--fresh] [--max-age MAX_AGE]
       [{types,publications,issuers}]
```

**`lege-latest`**

```text
usage: justro lege-latest [-h] [--json] [--fresh] [--max-age MAX_AGE]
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
