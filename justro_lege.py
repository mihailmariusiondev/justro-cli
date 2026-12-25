"""legislatie.just.ro (Portal Legislativ) readers: act search, act text and versions, act relations, catalogues.

Only parsing and the host-specific HTTP live here; pacing, cool-down, cache index and error classes come from
justro.py, which sets `J` to itself before any call (the portalquery SOAP code stays there).
"""
import datetime
import difflib
import hashlib
import html as htmllib
import json
import os
import re
import time
import unicodedata
import urllib.parse
import urllib.robotparser

import requests

J = None  # the justro module
BASE = "https://legislatie.just.ro"
HOST = "legislatie.just.ro"
PER_PAGE = 10  # the site's default result page; the page-size dropdown is never used (rule 16: the traffic of the page as opened)
LOOKUP_AGE = 7 * 86400
REL_KINDS = {"suferite": "actiuniSuferite", "induse": "actiuniInduse", "refera": "referaPe", "referit": "referitDe"}
NOMENCLATORS = {"types": "DocumentType", "publications": "PublishedInName", "issuers": "EmitentAct"}
FILTERS = {"title": "titlu", "text": "text1", "type": "tipdoc", "number": "numardoc", "issued_from": "semnatinceputtext", "issued_to": "semnatsfarsittext",
           "published_in": "publicatnume", "published_number": "publicatnumar", "published_from": "publicatinceputtext",
           "published_to": "publicatsfarsittext", "in_force_on": "datainvigoaretext", "issuer": "sectiuneact"}
AND, OR = "şi", "sau"  # the site's operator words: ASCII "si" is silently treated as "sau"


def cooldown():
    return f"{J.HOME}/cooldown-legislatie.json"


def norm(s):
    return re.sub(r"\s+", " ", htmllib.unescape(s or "").replace("\xa0", " ").replace("\ufeff", "")).strip()


def plain(s):  # lower-case ASCII form for name matching
    return "".join(c for c in unicodedata.normalize("NFKD", norm(s).casefold()) if not unicodedata.combining(c))


def strip_tags(h):
    return norm(re.sub(r"<[^>]+>", " ", h))


def iso(dmy):  # 17/07/2009 or 17.07.2009 -> 2009-07-17
    m = re.fullmatch(r"(\d\d)[/.](\d\d)[/.](\d{4})", dmy or "")
    return f"{m[3]}-{m[2]}-{m[1]}" if m else None


def site_date(value, flag):
    """--flag YYYY-MM-DD -> the site's yyyy/mm/dd."""
    if value is None:
        return None
    try:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            raise ValueError
        return datetime.date.fromisoformat(value).strftime("%Y/%m/%d")
    except ValueError as e:
        raise J.Failure(f"invalid date {value!r} for {flag}, expected YYYY-MM-DD", "usage", 2) from e


def robots_ok(url):
    """RFC 9309 as the other host does it, except that this site answers a missing robots.txt with a redirect to its error page (treated as absent)."""
    f = f"{J.HOME}/robots-legislatie.txt"
    if not (os.path.exists(f) and time.time() - os.path.getmtime(f) < 86400):
        J.pace(0, cooldown(), HOST)
        try:
            r = J.whole(requests.get(f"{BASE}/robots.txt", timeout=30, headers={"User-Agent": J.UA}, allow_redirects=False, stream=True))
        except requests.RequestException as e:
            raise J.Failure(f"robots.txt unreachable: {e}", "network", 4, True) from e
        if r.status_code in (401, 403, 429) or J.challenged(r):
            raise J.blocked(f"{HOST} robots.txt HTTP {r.status_code}{' challenge' if J.challenged(r) else ''}", r.headers, 3600 if r.status_code == 429 else 6 * 3600, cooldown())
        if r.status_code not in (200, 301, 302, 404, 410):
            raise J.Failure(f"{HOST} robots.txt HTTP {r.status_code}, stop", "http", 4, r.status_code >= 500)
        os.makedirs(J.HOME, exist_ok=True)
        J.save(f, r.text if r.status_code == 200 and not r.text.lstrip().startswith("<") else "")
    rp = urllib.robotparser.RobotFileParser()
    rp.parse(open(f, encoding="utf-8").read().splitlines())
    if not rp.can_fetch(J.UA, url):
        raise J.Failure(f"robots.txt of {HOST} disallows the requested URL", "blocked", 5)
    return rp.crawl_delay(J.UA) or 0


def fetch(method, path, data=None, *, max_age, attempts=3):
    """Cached paced GET/POST; returns (text, retrieved_utc, url). 404/500 'page not found' is not_found, 401/403/429/challenge writes the cool-down."""
    url = BASE + path
    k = hashlib.sha256((method + url + json.dumps(data, sort_keys=True)).encode()).hexdigest()
    row = J.db().execute("select file,ts from c where k=?", (k,)).fetchone()
    if row and os.path.exists(row[0]) and time.time() - os.path.getmtime(row[0]) < max_age:
        return open(row[0], encoding="utf-8").read(), row[1], url
    delay = robots_ok(url)
    for a in range(attempts):
        J.pace(delay, cooldown(), HOST)
        try:
            if method == "POST":
                x = J.whole(requests.post(url, data=data, timeout=60, headers={"User-Agent": J.UA}, allow_redirects=False, stream=True))
            else:
                x = J.whole(requests.get(url, timeout=60, headers={"User-Agent": J.UA}, allow_redirects=False, stream=True))
        except requests.RequestException as e:
            if a == attempts - 1:
                raise J.Failure(str(e), "network", 4, True) from e
            time.sleep(2 ** a * 3)
            continue
        if x.status_code in (401, 403, 429) or J.challenged(x):
            raise J.blocked(f"{HOST} HTTP {x.status_code}{' challenge' if J.challenged(x) else ''}", x.headers, 3600 if x.status_code == 429 else 6 * 3600, cooldown())
        if x.status_code >= 500 and "Pagina nu a fost gasita" not in x.text and a < attempts - 1:
            time.sleep(2 ** a * 3)
            continue
        break
    if x.status_code in (301, 302) or x.status_code == 404 or "Pagina nu a fost gasita" in x.text[:30000]:
        raise J.Failure(f"{HOST} has nothing at {path.split('?')[0]} for these parameters", "not_found", 4,
                        next_step="check the id or the filters; `justro lege-search` lists valid act ids")
    if x.status_code != 200:
        raise J.Failure(f"HTTP {x.status_code} from {HOST}", "http", 4, x.status_code >= 500)
    ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    f = f"{J.HOME}/raw/lege-{k[:16]}.html"
    J.save(f, x.text)
    J.db().execute("insert or replace into c values(?,?,?,?,?)", (k, "lege", json.dumps({"method": method, "path": path}), ts, f))
    J.db().commit()
    return x.text, ts, url


def drift(field):
    return J.Failure(f"lege: {HOST} page changed, {field} not found", "drift", 4, field=field)


# ---- catalogues -----------------------------------------------------------------------------------------------

def home(max_age):
    text, ts, url = fetch("GET", "/", max_age=max_age)
    return text, ts, url


def parse_select(h, select_id):
    m = re.search(rf'<select[^>]*id="{select_id}".*?</select>', h, re.S)
    if not m:
        raise drift(f"select {select_id}")
    return [{"id": v, "name": norm(label)} for v, label in re.findall(r'<option value="([^"]*)"[^>]*>([^<]*)', m[0]) if v]


def nomenclator(kind, max_age):
    h, ts, url = home(max(max_age, LOOKUP_AGE) if max_age else 0)
    values = parse_select(h, NOMENCLATORS[kind])
    return {"source_url": url, "retrieved_utc": ts, "kind": kind, "count": len(values), "truncated": False, "next_cursor": None, "values": values}


def contains(site, user):  # the site's names lost their diacritics to '?': a '?' matches any one character
    s, u = plain(site), plain(user)
    return any(all(a == b or a == "?" for a, b in zip(s[i:], u)) for i in range(len(s) - len(u) + 1))


def resolve(kind, value, flag, max_age):
    """--type/--published-in/--issuer: a numeric id passes as is, a name must match one catalogue entry (exact, else a unique part)."""
    if value is None or re.fullmatch(r"\d+", value):
        return value
    values = nomenclator(kind, max_age)["values"]
    exact = [v for v in values if len(plain(v["name"])) == len(plain(value)) and contains(v["name"], value)]
    near = exact or [v for v in values if contains(v["name"], value)]
    if len(near) == 1 or (exact and len({v["name"] for v in exact}) == 1):
        return (exact or near)[0]["id"]
    close = difflib.get_close_matches(plain(value), [plain(v["name"]) for v in values], 3, 0.6)
    names = [f'{v["id"]}={v["name"]}' for v in (near or [v for v in values if plain(v["name"]) in close])][:10]
    raise J.Failure(f"{flag} {value!r} " + ("matches several entries" if near else "is not in the catalogue"), "usage", 2,
                    next_step=(f"Pass the id: {', '.join(names)}." if names else f"See `justro lege-nomenclator {kind}`."))


# ---- search ---------------------------------------------------------------------------------------------------

ITEM = re.compile(r'<div class="search_result_item">(.*?)</div>\s*<hr', re.S)
LABEL = re.compile(r"^(?P<type>.+?)\s+(?:(?P<number>\d+)\s+)?(?P<date>\d\d/\d\d/\d{4})(?:\s+.+)?$")


def parse_label(label):
    m = LABEL.match(label)
    return (m["type"], m["number"], iso(m["date"])) if m else (label, None, None)


def parse_results(h):
    total = re.search(r"(\d+) document\(e\) g", h)
    if total is None:
        raise drift("result count")
    rows = []
    for block in ITEM.findall(h):
        link = re.search(r'<a href="/Public/DetaliiDocument/(\d+)">\d+\.\s*([^<]*)</a>', block)
        if not link:
            raise drift("result link")
        label = norm(link[2])
        kind, number, date = parse_label(label)
        paragraphs = re.findall(r"<p>(.*?)</p>", block, re.S)
        summary = strip_tags(paragraphs[1]) if len(paragraphs) > 1 else None
        force = re.search(r"Data intrarii in vigoare:\s*([^<]*)", block)
        issuer = re.search(r"EMITENT:?\s*(.*?)\s*PUBLICAT", summary or "", re.I)
        published = re.search(r"PUBLICAT ÎN:?\s*(.*)$", summary or "", re.I)
        rows.append({"id": link[1], "label": label, "type": kind, "number": number, "date": date, "issuer": issuer[1] if issuer else None,
                     "published_in": published[1] if published else None, "in_force_from": norm(force[1]) if force else None,
                     "summary": summary[:400] if summary else None, "url": f"{BASE}/Public/DetaliiDocument/{link[1]}"})
    more = re.search(r'<li class="PagedList-skipToNext"><a href', h) is not None
    return int(total[1]), rows, more


def build_query(f, max_age):
    q = {"titlu": f.get("title"), "text1": f.get("text"), "publicatnumar": f.get("published_number")}
    if q["publicatnumar"] is not None and not re.fullmatch(r"\d+", q["publicatnumar"]):
        raise J.Failure(f"invalid --published-number {q['publicatnumar']!r}, expected digits", "usage", 2)
    q["tipdoc"] = resolve("types", f.get("type"), "--type", max_age)
    q["publicatnume"] = resolve("publications", f.get("published_in"), "--published-in", max_age)
    q["sectiuneact"] = resolve("issuers", f.get("issuer"), "--issuer", max_age)
    for flag in ("issued_from", "issued_to", "published_from", "published_to", "in_force_on"):
        q[FILTERS[flag]] = site_date(f.get(flag), "--" + flag.replace("_", "-"))
    if f.get("number") is not None:
        q["numardoc"] = f["number"].replace("/", "-")
        if not re.fullmatch(r"\d{1,5}(-\d{4})?", q["numardoc"]):
            raise J.Failure(f"invalid --number {f['number']!r}, expected N or N/YYYY", "usage", 2)
    extra = [(AND, t) for t in f.get("and") or []] + [(OR, t) for t in f.get("or") or []]
    if len(extra) > 3:
        raise J.Failure("at most 3 --and/--or terms besides --text (the site has four text boxes)", "usage", 2)
    for i, (op, term) in enumerate(extra, 2):
        q[f"op{i}"], q[f"text{i}"] = op, term
    q = {k: v for k, v in q.items() if v is not None}
    if not q:
        raise J.Failure("give at least one filter, for example --title, --text, --type or --number", "usage", 2)
    return q


def search(f, limit, max_age, page=1):
    """Result pages from `page` on, 10 acts per request, until the rows wanted, the end of the results or the request budget."""
    q = build_query(f, max_age)
    rows, total, ts, more = [], 0, None, True
    while more and (limit is None or len(rows) < limit):
        try:
            text, ts, url = fetch("GET", "/Public/RezultateCautare?" + urllib.parse.urlencode({**({"page": page} if page > 1 else {}), **q}), max_age=max_age)
        except J.Budget:
            if ts is None:
                raise
            break
        total, got, more = parse_results(text)
        if total and not got:
            if page > -(-total // PER_PAGE):
                raise J.Failure(f"--cursor {page} is past the last result page", "usage", 2, next_step="run again without --cursor")
            raise J.Failure(f"lege: {HOST} says {total} acts match but none could be read on page {page}: the result markup changed", "drift", 4, field="result rows")
        if got and not more and total > page * PER_PAGE:
            raise J.Failure(f"lege: {HOST} says {total} acts match but page {page} has no link to the next one: the result markup changed", "drift", 4, field="next page link")
        rows += got
        page += 1
        more = more and bool(got)
    cut = limit is not None and len(rows) > limit  # no cursor then: this page's own number would return the same rows for ever
    nxt = str(page) if more and not cut else None
    rows = rows[:limit] if limit is not None else rows
    return {"source_url": BASE + "/Public/RezultateCautare", "retrieved_utc": ts, "total": total, "count": len(rows), "next_cursor": nxt,
            "truncated": cut or nxt is not None, "requests": J.BUDGET["used"], "acte": rows}


# ---- one act --------------------------------------------------------------------------------------------------

def block_text(h):
    h = re.sub(r"<(script|style)\b.*?</\1>", "", h, flags=re.S | re.I)
    h = re.sub(r"<br\s*/?>|</(?:p|div|tr|li|table|h\d)>|<table[^>]*>|<span[^>]*display:\s*block[^>]*>", "\n", h, flags=re.I)
    h = re.sub(r'<span class="S_(?:DEN|HDR|PUB|ART|ALN|LIT|PCT|NTA|PAR)"', lambda m: "\n" + m[0], h)
    h = re.sub(r"</t[dh]>", " ", h, flags=re.I)
    h = htmllib.unescape(re.sub(r"<[^>]+>", "", h)).replace("\xa0", " ")
    return "\n".join(line for line in (re.sub(r"[ \t]+", " ", x).strip() for x in h.split("\n")) if line)


def parse_act(h):
    title = re.search(r"<title>(.*?) - Portal Legislativ</title>", h, re.S)
    act_id = re.search(r'name="id_act" value="(\d+)"', h)
    body = re.search(r'<div id="div_Forma(consolidata|republicate|debaza)"[^>]*data-state="loaded">(.*?)(?=<div id="div_Forme|<div id="div_Forma(?:consolidata|republicate|debaza)"|<div id="fisa_act_container")', h, re.S)
    if not (title and act_id and body):
        raise drift("title, id_act or the act text block")
    inner = body[2]

    def field(cls):
        m = re.search(rf'class="{cls}">(.*?)</span>', inner, re.S)
        return strip_tags(m[1]) if m else None
    history = re.search(r'id="istoric_fa"[^>]*>(.*?)</div>', h, re.S)
    versions = []
    for tag in re.findall(r"<a title='Consolidarea din (\d\d\.\d\d\.\d{4})'([^>]*)>", history[1]) if history else []:
        link = re.search(r"DetaliiDocument/(\d+)", tag[1])
        versions.append({"date": iso(tag[0]), "id": link[1] if link else act_id[1], "current": link is None})
    text = block_text(inner)
    refs = {}  # a short body only points at the act that holds the text (a law that publishes a code)
    for rid, name in re.findall(r"DetaliiDocumentAfis/(\d+)\">([^<]*)<", inner):
        refs.setdefault(rid, norm(name))
    only = re.search(r'<span class="S_PAR"[^>]*><span class="S_REF"><A href="[^"]*DetaliiDocumentAfis/(\d+)"[^>]*>[^<]*</A></span></span>(?:\s|</div>)*$', inner)
    return {"label": norm(title[1]), "id_act": act_id[1], "form": {"consolidata": "consolidated", "republicate": "republished", "debaza": "base"}[body[1]],
            "title": field("S_DEN"), "law": field("S_HDR"), "issuer": field("S_EMT_BDY"), "published_in": field("S_PUB_BDY"), "versions": versions,
            **({"points_to": [{"id": k, "name": v} for k, v in refs.items()]} if len(text) < 1000 and refs else {}),
            **({"text_in": only[1]} if only and len(text) < 1000 else {})}, text


def act(act_id, *, base, at, include_text, max_chars, out, max_age, follow=True):
    if not re.fullmatch(r"\d{1,9}", act_id):
        raise J.Failure(f"invalid act id {act_id!r}, expected digits (see `justro lege-search`)", "usage", 2)
    if base and at:
        raise J.Failure("--base is the text as first published, --at a later consolidated version: give one of them", "usage", 2)
    path = f"/Public/DetaliiDocument/{act_id}" + ("?isFormaDeBaza=True&rep=True" if base else "")
    h, ts, url = fetch("GET", path, max_age=max_age)
    meta, text = parse_act(h)
    ref = meta.pop("text_in", None)
    if ref and follow:  # a law that publishes a code has no body but a link to the act holding it: that link is what a reader clicks
        return {**act(ref, base=base, at=at, include_text=include_text, max_chars=max_chars, out=out, max_age=max_age, follow=False), "followed_from": act_id}
    if base:
        meta["form"] = "base"
    if at:
        day = site_date(at, "--at").replace("/", "-")
        older = [v for v in meta["versions"] if v["date"] <= day]
        if not older:
            raise J.Failure(f"no consolidated version of act {act_id} on or before {at}", "not_found", 4,
                            next_step="the oldest is " + (min(v["date"] for v in meta["versions"]) if meta["versions"] else "unknown") + "; run `justro lege-get` without --at for the list")
        pick = max(older, key=lambda v: v["date"])
        if not pick["current"]:
            h, ts, url = fetch("GET", f"/Public/DetaliiDocument/{pick['id']}", max_age=max_age)
            meta, text = parse_act(h)
        meta["at"] = {"requested": at, "version": pick["date"]}
    data = {"source_url": url, "retrieved_utc": ts, "id": act_id, **meta, "text_chars": len(text)}
    if out:
        J.save(out, text + "\n")
        data["text_file"] = out
    if include_text:
        cut = bool(max_chars) and len(text) > max_chars
        data.update(text=text[:max_chars] if cut else text, text_truncated=cut, truncated=cut)
        if cut:
            data["note"] = f"TRUNCATED: the text is cut at {max_chars} of {len(text)} characters; --max-chars 0 returns all of it, --out FILE (absolute path) saves it whole"
    return data


# ---- relations (fisa act) -------------------------------------------------------------------------------------

ROW = re.compile(r"<tr><td[^>]*>([^<]*)</td><td[^>]*>([^<]*)</td><td[^>]*><a[^>]*href='[^']*DetaliiDocument/(\d+)[^']*'>([^<]*)</a></td></tr>")


def parse_relations(payload):
    try:
        h = json.loads(payload)["acte"]
    except (ValueError, KeyError, TypeError) as e:
        raise drift("acte") from e
    rows = []
    for section, relation, rid, label in ROW.findall(h):
        label = norm(label)
        kind, number, date = parse_label(label)
        rows.append({"section": norm(section), "relation": norm(relation), "id": rid, "label": label, "type": kind, "number": number, "date": date})
    if not rows and "Nu exist" not in h and "<td align='center'" in h:
        raise drift("relation rows")
    return rows


def relations(act_id, kinds, section, max_age):
    if not re.fullmatch(r"\d{1,9}", act_id):
        raise J.Failure(f"invalid act id {act_id!r}, expected digits (see `justro lege-search`)", "usage", 2)
    data, ts = {}, None
    for kind in kinds:
        text, ts, url = fetch("POST", f"/Public/{REL_KINDS[kind]}", {"contor": act_id}, max_age=max_age)
        rows = parse_relations(text)
        data[kind] = [r for r in rows if section is None or plain(r["section"]) == plain(section)]
    return {"source_url": BASE + "/Public/", "retrieved_utc": ts, "id": act_id, "counts": {k: len(v) for k, v in data.items()}, "truncated": False, "next_cursor": None, **data}


# ---- home page ------------------------------------------------------------------------------------------------

def latest(max_age):
    h, ts, url = home(max_age)
    block = re.search(r"Ultimele acte publicate.*?</fieldset>", h, re.S | re.I)
    if not block:
        raise drift("latest acts list")
    acts = []
    for rid, label in re.findall(r'<A href="/Public/DetaliiDocument/(\d+)"[^>]*>([^<]*)</A>', block[0], re.I):
        kind, number, date = parse_label(norm(label))
        acts.append({"id": rid, "label": norm(label), "type": kind, "number": number, "date": date, "url": f"{BASE}/Public/DetaliiDocument/{rid}"})
    codes = h[h.find("<h1>Noile Coduri</h1>"):block.start()] if "<h1>Noile Coduri</h1>" in h else ""
    codes_rows = [{"id": (m := re.search(r"/Public/DetaliiDocument/(\d+)$", href)) and m[1], "name": norm(name), "url": urllib.parse.urljoin(BASE, href)}
                  for href, name in re.findall(r'<a [^>]*href="([^"]+)"[^>]*>([^<]*)</a>', codes)]  # also the external English-translation files
    return {"source_url": url, "retrieved_utc": ts, "count": len(acts), "truncated": False, "next_cursor": None, "latest": acts, "codes": codes_rows}
