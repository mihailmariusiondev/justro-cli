# Coverage

What the three public sites offer, and the command that covers each feature.
Inventory taken 15/12/2026 from the sites' own pages, forms, scripts and the
published service descriptions. Status: **done** (before this audit), **added**
(this audit), **impossible** (with the reason), **skipped** (with the reason).
Every site here is public and anonymous: there is no login, no account and no
write operation anywhere, so nothing needs a test account.

## portalquery.just.ro (court records, SOAP service)

| Feature | Command | Status |
|---|---|---|
| Case search by number (`CautareDosare`) | `dosar --nr` | done |
| Case search by party name, object, court, registration window | `dosar --parte --obiect --inst --from --to` | done |
| Case search by last-modified window (`CautareDosare2`) | `dosar --modified-from --modified-to` | done |
| Case record: parties, sessions with outcome, appeals | inside every `dosar` row (`parti`, `sedinte`, `caiAtac`) | done |
| Capped answers (1000 rows) | `dosar --split` halves the date window | done |
| Court agenda of one day (`CautareSedinte`) | `sedinte DAY --inst` | done |
| Code lists: courts, case categories, stages, document types | `nomenclator institutii\|categorii\|stadii\|documente` | done |
| `HelloWorld` operation | none | skipped: a liveness probe that returns a constant, no data |

## portal.just.ro (the court web application)

| Feature | Command | Status |
|---|---|---|
| Every page and form of the web application | none | impossible: the site answers every request with a Cloudflare managed challenge (`cf-mitigated: challenge`, "Just a moment..."). A client that is not a browser cannot pass it and this CLI does not try to; the three searches the SOAP service offers (above) are what the application is built on. Anything the web application adds on top could not be inventoried. |

## legislatie.just.ro (legislation portal)

| Feature | Command | Status |
|---|---|---|
| Simple search: words in the title, with `*` and `?` wildcards and exact phrases | `lege-search --title` | added |
| Simple search: words in the text, up to four terms joined with AND / OR | `lege-search --text --and --or` | added |
| Advanced filter: document type (172 values) | `lege-search --type` (id or name) | added |
| Advanced filter: document number and year | `lege-search --number N` or `N/YYYY` | added |
| Advanced filter: signing date range | `lege-search --issued-from --issued-to` | added |
| Advanced filter: publication (Monitorul Oficial, Buletinul Oficial, ...), issue number, publication date range | `lege-search --published-in --published-number --published-from --published-to` | added |
| Advanced filter: acts in force on a date | `lege-search --in-force-on` | added |
| Advanced filter: issuing body (516 values) | `lege-search --issuer` (id or name) | added |
| Result list: 10 to 50 per page, paging, total count | `lege-search --limit --all`, `total`, `truncated` | added |
| "Other acts by this issuer" and "other acts from this publication" buttons | `lege-search --issuer`, `--published-*` (the first button redirects to the same search, `sectiuneact=ID`) | added |
| Catalogues behind the form (types, publications, issuers) | `lege-nomenclator types\|publications\|issuers` | added |
| Act page: title, issuer, publication, consolidated text | `lege-get ID --text` | added |
| Act page: history of consolidations and one version in force at a date | `lege-get ID` (`versions`), `--at DATE`, or `lege-get VERSION_ID` | added |
| Act page: base form as first published | `lege-get ID --base` | added |
| Act page: table of contents | inside the text of `lege-get --text` (the headings are text lines) | added |
| Act sheet "Actiuni suferite" (amended by) | `lege-links ID --kind suferite` | added |
| Act sheet "Actiuni induse" (amends) | `lege-links ID --kind induse` | added |
| Act sheet "Refera pe" (refers to) | `lege-links ID --kind refera` | added |
| Act sheet "Referit de" (referred by), with the article selector | `lege-links ID --kind referit --section "ART. N"` (the selector is applied locally to the same rows) | added |
| Printable form (`/Public/FormaPrintabila/<token>`, a per-session link) | `lege-get ID --text --out FILE` gives the same text | skipped: a session token page with the same content |
| Home page: latest acts in Monitorul Oficial | `lege-latest` | added |
| Home page: the new codes, with English translations hosted on www.just.ro | `lege-latest` (`codes`, the external files with their URL and no act id) | added |
| Web service `GetToken` + `Search` (documented at `/ServiciulWebLegislatie.htm`, SOAP) | none | skipped: it filters only by year, number, title and text and returns the same acts as `lege-search`, without ids that `lege-get` accepts |
| Static pages: project description, features, useful links, terms and conditions, data-protection link, N-Lex, user-guide PDF | none | skipped: no data to read; the terms are quoted in the README |

Counts: court service 8 features (7 done before this audit, 1 skipped);
legislation portal 24 features (21 added, 3 skipped with a reason); the court
web application is impossible behind its challenge.
