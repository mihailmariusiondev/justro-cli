#!/usr/bin/env -S uv run --quiet --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["requests==2.34.2", "cli-session @ git+https://github.com/mihailmariusiondev/cli-session@cddc8d076c4f55ae123e18b930176275a1a4174b"]
# ///
"""portalquery.just.ro (Portal instantelor) read-only SOAP client: cached, rate-limited, JSON envelope."""
import argparse
import datetime
import difflib
import email.utils
import fcntl
import hashlib
import html
import json
import os
import re
import sqlite3
import sys
import tempfile
import time
import urllib.robotparser
import xml.etree.ElementTree as ET
from contextlib import closing

import requests
from cli_session import Busy, require_installed
from cli_session.cli import hint
from cli_session.pacing import Count

import justro_lege as lege  # ty: ignore[import-not-found] -- beside this file; ty reads a uv script on its own
from justro_shape import (  # ty: ignore[import-not-found]
    ENUMS,
    NS,
    OPERATIONS,
    SOAP,
    WSDL,
    XSD,
    missing_optional,
    schema_errors,
    soap_records,
)

URL = "http://portalquery.just.ro/query.asmx"
HOME = os.environ.get("JUSTRO_HOME") or os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), "justro-cli")
VERSION = "2.1.0"
UA = f"justro-cli/{VERSION} (read-only)"
_db = []


def db():  # lazy so that `doctor` and --help create nothing
    if not _db:
        os.makedirs(f"{HOME}/raw", exist_ok=True)
        _db.append(sqlite3.connect(f"{HOME}/cache.sqlite"))
        _db[0].execute("create table if not exists c(k text primary key, op text, params text, ts text, file text)")
    return _db[0]


class Failure(Exception):
    def __init__(self, message, kind, code, retryable=False, next_step=None, *, field=None):
        super().__init__(message)
        self.kind, self.code, self.retryable = kind, code, retryable
        self.next_step = next_step
        self.field = field


class Budget(Failure):
    """The run's request budget is spent (rule 16: 20 requests, 200 with --all); callers turn it into a partial result with a cursor."""


CAP, CAP_ALL = 20, 200
BUDGET = {"cap": CAP, "used": 0}
RESUME = {}  # the cursor of the first window the budget cut off (dosar --split)


def show(data):
    kind = next((k for k in ("dosare", "sedinte", "acte") if k in data), None)
    if kind and any(arg.split("=")[0] == "--fields" for arg in sys.argv):  # only the keys asked for: the layouts below need them all
        for row in data[kind]:
            print(" | ".join(v if isinstance(v, str) else json.dumps(v, ensure_ascii=False) for v in row.values()))
        data = {**data, kind: []}
    for d in data.get("dosare", []):
        print(d["numar"], d["institutie"], d["departament"] or "", (d["data"] or "")[:10], d["categorie"], "|", d["stadiu"], "|", d["obiect"])
        print("   parti:", "; ".join(f'{p["nume"]} ({p["calitate"]})' for p in d["parti"]))
        for s in d["sedinte"]:
            print("   sedinta", (s["data"] or "")[:10], s["solutie"] or "", "|", (s["solutieSumar"] or "")[:160].replace("\n", " "), "|", s["documentSedinta"] or "", s["numarDocument"] or "")
        for c in d["caiAtac"]:
            print("   cale de atac", (c.get("dataDeclarare") or "")[:10], c.get("tipCaleAtac"), "|", (c.get("parteDeclaratoare") or "").strip(" ,"))
    for s in data.get("sedinte", []):
        print((s["data"] or "")[:10], s.get("ora"), s.get("departament"), "complet", s.get("complet"), "|", ", ".join(f'{d["numar"]} ({d.get("stadiuProcesualNume")})' for d in s.get("dosare") or []))
    for a in data.get("acte", []):
        print(a["id"], a["label"], "|", a["issuer"] or "", "|", a["published_in"] or "")
    if "latest" in data:
        print("\n".join([f'{a["id"]} {a["label"]}' for a in data["latest"]] + [f'{c["id"] or "-"} {c["name"]} {c["url"]}' for c in data["codes"]]))
    if "versions" in data:
        print(data["label"], "|", data["title"] or "", "|", data["issuer"] or "", "|", data["published_in"] or "")
        print("versions:", ", ".join(f'{v["date"]}={v["id"]}' for v in data["versions"]) or "none")
        print(data.get("text") or f'text: {data["text_chars"]} characters (use --text or --out FILE)')
    for kind in lege.REL_KINDS:
        for r in data.get(kind, []) if "counts" in data else []:
            print(kind, r["section"], r["relation"], r["id"], r["label"])
    if "values" in data:
        print("\n".join(v if isinstance(v, str) else f'{v["id"]}={v["name"]}' for v in data["values"]))
    if "checks" in data:
        print("COMMAND       STATUS REASON")
    for check in data.get("checks", []):
        print(f'{check["command"]:<13} {check["status"]:<5} {check["reason"]}')
    if "exit_codes" in data:  # doctor
        print(json.dumps(data, ensure_ascii=False, indent=1))
    note = data.get("note")
    if data.get("truncated"):  # on stdout too: a cut answer must not pass for a whole one behind 2>/dev/null
        note = note or f"TRUNCATED: only {data['count']} rows shown; " + (f"raise --limit, or continue with --cursor {data['next_cursor']}" if data.get("next_cursor") else "raise --limit or pass --all" + (" (1000 or more dosare: --split)" if "dosare" in data else ""))
        print(note)
    if note:
        print(note, file=sys.stderr)


NEXT = {"drift": "check the named field against the portal response before trusting this command; report the changed field",
        "usage": "run `justro --help` or `justro <command> --help`",
        "blocked": "stop: the service or robots.txt refused. Do not retry before the cool-down in `justro doctor --json` (cooldown) ends",
        "network": "retry later; `justro doctor --live` makes one robots.txt request to test the connection",
        "http": "the service answered unexpectedly; retry once later, if it repeats the service changed",
        "soap_fault": "read the SOAP fault; verify any court code with `justro nomenclator` before changing the query",
        "error": "run `justro doctor --json` and read the message"}


def out(ok, data=None, error=None, code=0, json_out=True, outcome=None, warnings=()):
    if error:  # complete the error object (read-only CLI: nothing is ever written upstream)
        kind = error.get("code", "error")
        error = {"code": kind, "message": error["message"], "retryable": error.get("retryable", False), "write_happened": False, "next_step": error.get("next_step") or NEXT.get(kind, NEXT["error"])}
    if data and "retrieved_utc" in data:
        data["cache_hit"] = BUDGET["used"] == 0
    env = {"schema_version": 2, "ok": ok, "outcome": outcome or ("ok" if ok else (error or {})["code"]), "exit_code": code, "data": data, "error": error}
    if warnings:
        env["warnings"] = warnings
    if json_out:
        print(json.dumps(env, ensure_ascii=False, indent=1))
    elif ok:
        show(data)
    else:
        if data is not None:
            show(data)
        assert error  # "ok": false always comes with its error
        print(error["message"], error["next_step"], sep="\n", file=sys.stderr)
    sys.exit(code)


def body(op, p):
    def t(n, v, nil=False):
        return f'<{n} xsi:nil="true"/>' if v is None and nil else ("" if v is None else f"<{n}>{html.escape(v, quote=False)}</{n}>")
    if op.startswith("CautareDosare"):
        b = t("numarDosar", p.get("nr")) + t("obiectDosar", p.get("obiect")) + t("numeParte", p.get("parte")) + t("institutie", p.get("inst"), 1) + t("dataStart", p.get("start"), 1) + t("dataStop", p.get("stop"), 1)
        if op == "CautareDosare2":
            b += t("dataUltimaModificareStart", p.get("mstart"), 1) + t("dataUltimaModificareStop", p.get("mstop"), 1)
    else:
        b = t("dataSedinta", p["day"]) + t("institutie", p["inst"])
    return ('<?xml version="1.0" encoding="utf-8"?><soap:Envelope xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
            'xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/"><soap:Body>' f'<{op} xmlns="{NS}">{b}</{op}></soap:Body></soap:Envelope>')


COOLDOWN = f"{HOME}/cooldown.json"


def retry_after(headers, default):
    """Retry-After in seconds (delta or HTTP-date), else default."""
    value = (headers.get("Retry-After") or "").strip()
    if value.isdigit():
        return int(value)
    try:
        return max(0, int(email.utils.parsedate_to_datetime(value).timestamp() - time.time()))
    except (TypeError, ValueError, IndexError):
        return default


def blocked(message, headers=None, default=6 * 3600, cooldown=COOLDOWN):
    """Terminal refusal: write the cool-down every later run honours, then halt (exit 5)."""
    until = time.time() + max(60, retry_after(headers or {}, default))
    os.makedirs(HOME, exist_ok=True)
    save(cooldown, json.dumps({"until": until, "until_utc": stamp(until), "reason": message}))
    return Failure(f"{message}; cool-down until {stamp(until)}", "blocked", 5)


def cooling(path):
    """The cool-down file, or None. One that cannot be read counts as active: it was a block, only its end is lost."""
    try:
        with open(path) as f:
            c = json.load(f)
        if not 0 <= c["until"] < float("inf"):  # NaN too: it would compare as ended
            raise ValueError
        return {**c, "until_utc": c["until_utc"], "reason": c["reason"], "active": c["until"] > time.time()}
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError):
        return {"until": None, "until_utc": None, "reason": "the cool-down file cannot be read", "active": True}


CHALLENGE_MARKERS = (b"_cf_chl_opt", b"<title>Just a moment", b"captcha-delivery.com")  # only on a challenge page
WIDGET_MARKERS = (b"/cdn-cgi/challenge-platform/", b"g-recaptcha", b"h-captcha")  # also on normal pages (Cloudflare's JS script, contact forms): count only with an error status


def challenged(r):
    """A bot challenge is a block whatever the status code (Cloudflare header or challenge-page marker; a widget marker only with an error status)."""
    head = r.content[:8192]
    return (r.headers.get("cf-mitigated", "").lower() == "challenge" or any(m in head for m in CHALLENGE_MARKERS)
            or (r.status_code >= 400 and any(m in head for m in WIDGET_MARKERS)))


def whole(r):
    """A `stream=True` answer with its body read. Cut half-way it is a network error, unless the status, headers or the part that came already say block."""
    parts = []
    try:
        for part in r.iter_content(64):  # small: a cut loses the piece being read
            parts.append(part)
    except requests.RequestException:
        r._content = b"".join(parts)
        if r.status_code not in (401, 403, 429) and not challenged(r):
            raise
    r._content = b"".join(parts)  # where requests keeps it for .content and .text
    return r


def last_request(path):
    """Time of the last request, 0 when there was none. A damaged clock counts as just now: the run waits its pause and the next write repairs it."""
    try:
        with open(path) as f:
            last = float(f.read())
        return last if 0 <= last <= time.time() else time.time()  # NaN, infinite or a date still to come
    except FileNotFoundError:
        return 0
    except (OSError, ValueError):
        return time.time()


def pace(delay=0, cooldown=COOLDOWN, host="portalquery.just.ro"):
    require_installed()  # every request of both hosts is preceded by this call: refuses outside a mise install
    os.makedirs(HOME, exist_ok=True)
    first = not os.path.exists(f"{HOME}/request-clock")
    with open(f"{HOME}/request-clock", "a+") as clock:  # one clock for both hosts: never two requests within ten seconds
        fcntl.flock(clock, fcntl.LOCK_EX)  # the clock lock also guards the cool-down check across processes
        cool = cooling(cooldown)
        if cool and cool["active"]:
            if cool["until_utc"] is None:  # start a new one, so that it ends by itself
                raise blocked(f"{host}: {cool['reason']}", cooldown=cooldown)
            raise Failure(f"{host} is cooling down until {cool['until_utc']} ({cool['reason']})", "blocked", 5)
        if BUDGET["used"] >= BUDGET["cap"]:
            raise Budget(f"request budget of {BUDGET['cap']} used up", "local", 1, next_step="run again with the cursor of the result, or pass --all (200 requests)")
        BUDGET["used"] += 1
        try:
            Count("justro").take(deadline=time.time() + 120)  # both hosts, in the one total of all programs
        except Busy as busy:
            raise Failure(f"{host} is at its request cap until {stamp(busy.until)}; nothing was sent", "busy", 5, True, "wait until then, then run it again") from None
        last = 0 if first and not os.path.getsize(clock.name) else last_request(clock.name)  # opening it made an empty one
        time.sleep(max(0, last + max(delay, 10) - time.time()))
        clock.seek(0)
        clock.truncate()
        clock.write(str(time.time()))


def save(path, content):
    with tempfile.NamedTemporaryFile(dir=os.path.dirname(path), mode="w", encoding="utf-8", delete=False) as tmp:
        try:
            tmp.write(content)
            tmp.close()
            os.replace(tmp.name, path)
        finally:
            if os.path.exists(tmp.name):
                os.unlink(tmp.name)


def robots_ok(url, force=False):
    """RFC 9309: 404/410 = everything allowed; any other failure = stop. Cached 24 h."""
    f = f"{HOME}/robots.txt"
    if force or not (os.path.exists(f) and time.time() - os.path.getmtime(f) < 86400):
        pace()
        try:
            # The official portal serves HTTP and the HTTPS WSDL returns 525.
            r = whole(requests.get(URL.rsplit("/", 1)[0] + "/robots.txt", timeout=30, headers={"User-Agent": UA}, allow_redirects=False, stream=True))  # nosemgrep: python.lang.security.audit.insecure-transport.requests.request-with-http.request-with-http
        except requests.RequestException as e:
            raise Failure(f"robots.txt unreachable: {e}", "network", 4, True) from e
        if r.status_code in (401, 403, 429) or challenged(r):  # never cache a challenge page as rules
            raise blocked(f"robots.txt HTTP {r.status_code}{' challenge' if challenged(r) else ''}", r.headers, 3600 if r.status_code == 429 else 6 * 3600)
        if r.status_code not in (200, 404, 410):
            raise Failure(f"robots.txt HTTP {r.status_code}, stop", "http", 4, r.status_code >= 500)
        save(f, r.text if r.status_code == 200 else "")
    rp = urllib.robotparser.RobotFileParser()
    rp.parse(open(f, encoding="utf-8").read().splitlines())
    if not rp.can_fetch(UA, url):
        raise Failure("robots.txt disallows the requested URL", "blocked", 5,
                      next_step="stop: the requested URL is disallowed; use `justro doctor --json` to inspect the 24-hour robots.txt cache")
    return rp.crawl_delay(UA) or 0


def call(op, p, max_age=86400, *, warnings=None, attempts=4):
    k = hashlib.sha256((op + json.dumps(p, sort_keys=True)).encode()).hexdigest()
    r = db().execute("select file,ts from c where k=?", (k,)).fetchone()
    if r and os.path.exists(r[0]) and time.time() - os.path.getmtime(r[0]) < max_age:
        return parse_response(op, open(r[0], encoding="utf-8").read(), warnings), r[1]
    delay = robots_ok(URL + "?WSDL" if op == "WSDL" else URL)
    for a in range(attempts):  # exponential backoff on 5xx (not SOAP faults) and network errors; 401/403/429 halt
        pace(delay)
        try:
            if op == "WSDL":
                # The official portal serves HTTP and the HTTPS WSDL returns 525.
                x = whole(requests.get(URL + "?WSDL", timeout=60, headers={"User-Agent": UA}, allow_redirects=False, stream=True))  # nosemgrep: python.lang.security.audit.insecure-transport.requests.request-with-http.request-with-http
            else:
                # The official portal serves HTTP and the HTTPS WSDL returns 525.
                x = whole(requests.post(URL, data=body(op, p).encode(), timeout=60, headers={"User-Agent": UA, "Content-Type": "text/xml; charset=utf-8", "SOAPAction": f'"{NS}/{op}"'}, allow_redirects=False, stream=True))  # nosemgrep: python.lang.security.audit.insecure-transport.requests.request-with-http.request-with-http
        except requests.RequestException as e:
            if a == attempts - 1:
                raise Failure(str(e), "network", 4, True) from e
            time.sleep(2 ** a * 3)
            continue
        if x.status_code in (401, 403, 429) or challenged(x):
            raise blocked(f"HTTP {x.status_code}{' challenge' if challenged(x) else ''}", x.headers, 3600 if x.status_code == 429 else 6 * 3600)
        fault = re.search(r"<faultstring>(.*?)</faultstring>", x.text, re.S) if x.status_code == 500 else None
        if fault:  # the service judged the query itself: resending it gives the same answer
            raise Failure(f"SOAP fault: {html.unescape(fault.group(1).strip())[:300]}", "soap_fault", 4)
        if 500 <= x.status_code < 600 and a < attempts - 1:
            time.sleep(2 ** a * 3)
            continue
        break
    if x.status_code != 200:
        raise Failure(f"HTTP {x.status_code}: {x.text[:200]}", "http", 4, x.status_code >= 500)
    payload = parse_response(op, x.text, warnings)
    ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    f = f"{HOME}/raw/{k[:16]}.xml"
    save(f, x.text)
    db().execute("insert or replace into c values(?,?,?,?,?)", (k, op, json.dumps(p), ts, f))
    db().commit()
    return payload, ts


def clean(xml):  # the service emits invalid XML character references now and then
    def keep(m):
        n = int(m.group(1)[1:], 16) if m.group(1)[0] in "xX" else int(m.group(1))
        return m.group(0) if n in (9, 10, 13) or 32 <= n <= 0xD7FF or 0xE000 <= n <= 0xFFFD or 0x10000 <= n <= 0x10FFFF else ""
    return re.sub(r"&#([xX][0-9a-fA-F]+|[0-9]+);", keep, xml)


def drift(op, field):
    command = {"WSDL": "nomenclator", "CautareSedinte": "sedinte"}.get(op, "dosar")
    return Failure(f"{command}: {op}.{field} changed", "drift", 4, field=field)


LISTS = ("sedinte", "parti", "caiAtac", "dosare")


def parse_response(op, xml, warnings=None):
    try:
        root = ET.fromstring(clean(xml))
    except ET.ParseError as exc:
        raise drift(op, "XML") from exc
    if op == "WSDL":
        if root.tag != WSDL:
            raise drift(op, "definitions")
        return root
    try:
        result = soap_records(root, op)
    except ValueError as exc:
        raise drift(op, str(exc)) from exc
    def warn(path, reason):
        command = "sedinte" if op == "CautareSedinte" else "dosar"
        field = ".".join(map(str, path))
        message = f"{command}: {op}.{field} {reason}"
        if warnings is not None:
            warnings.append(message)
        if "--json" not in sys.argv:  # the envelope has it: a second copy breaks a reader of 2>&1
            print(f"warning: {message}", file=sys.stderr)

    missing = {}  # one warning per field, not per row: a 1000-row answer would print 1000 lines
    for path in missing_optional(result, OPERATIONS[op]):
        key = tuple("*" if isinstance(k, int) else k for k in path)
        missing[key] = missing.get(key, 0) + 1
    for key, n in missing.items():
        warn(key, f"is optional and missing or empty in {n} row{'s' if n > 1 else ''}")
    for path, optional in list(schema_errors(result, OPERATIONS[op])):
        if not optional or path[-1] in LISTS:  # dropping a list would read as "no hearings"
            raise drift(op, ".".join(map(str, path)))
        warn(path, "changed")
        parent = result
        for key in path[:-1]:
            parent = parent[key]
        parent.pop(path[-1])
    return result


def enum_values(root, kind):
    path = f'.//{XSD}simpleType[@name="{ENUMS[kind]}"]/{XSD}restriction/{XSD}enumeration'
    values = [node.get("value") for node in root.findall(path)]
    if not values or not all(values) or len(set(values)) < len(values):
        raise drift("WSDL", f"{ENUMS[kind]}.enumeration.value")
    return values


def dosare(records):
    res = []
    for d in records:
        res.append({"numar": d.get("numar"), "numarVechi": d.get("numarVechi"), "data": d.get("data"), "institutie": d.get("institutie"), "departament": d.get("departament"), "categorie": d.get("categorieCazNume"), "stadiu": d.get("stadiuProcesualNume"),
                    "categorieCaz": d.get("categorieCaz"), "stadiuProcesual": d.get("stadiuProcesual"),
                    "obiect": d.get("obiect"), "dataModificare": d.get("dataModificare"), "parti": [{"nume": p.get("nume"), "calitate": p.get("calitateParte")} for p in d.get("parti") or []],
                    "sedinte": [{k: s.get(k) for k in ("complet", "data", "ora", "solutie", "solutieSumar", "dataPronuntare", "documentSedinta", "numarDocument", "dataDocument")} for s in d.get("sedinte") or []], "caiAtac": d.get("caiAtac") or []})
    return res


def window(p):
    """The date pair --split halves: the first one that spans more than one day."""
    return next(((a, b) for a, b in (("start", "stop"), ("mstart", "mstop")) if p.get(a) and p.get(b) and p[a][:10] < p[b][:10]), None)


def search(p, max_age, split, limit=None, *, warnings=None):
    """CautareDosare, or CautareDosare2 when a modification window is given. The service caps at 1000 rows: --split halves the date window until each part is under it.
    When the request budget runs out, the rows read so far are returned and RESUME ("key": the date --cursor moves) gets "cursor", the start of the first window not read."""
    op = "CautareDosare2" if p.get("mstart") or p.get("mstop") else "CautareDosare"
    try:
        records, ts = call(op, p, max_age, warnings=warnings)
    except Budget:
        if RESUME:  # one-day windows too, or the next run would skip that day
            RESUME.setdefault("cursor", p[RESUME["key"]][:10])
        raise
    r = [{**d, "source_url": URL, "source_op": op, "retrieved_utc": ts} for d in dosare(records)]
    capped = len(r) >= 1000
    if split and capped and not window(p) and warnings is not None:
        warnings.append(f"1000 or more dosare{' on ' + p['start'][:10] if p.get('start') else ''}: the service shows no more and a day cannot be split; narrow with --inst, --parte or --obiect")
    if split and capped and window(p):
        start, stop = window(p)
        a, b = (datetime.date.fromisoformat(p[k][:10]) for k in (start, stop))
        mid = a + (b - a) // 2
        left, _, left_capped = search({**p, stop: f"{mid}T23:59:59"}, max_age, split, limit, warnings=warnings)
        if limit and len(left) >= limit:  # enough rows: skip the remaining SOAP reads
            return left, ts, True
        try:
            right, _, right_capped = search({**p, start: f"{mid + datetime.timedelta(days=1)}T00:00:00"}, max_age, split, limit, warnings=warnings)
        except Budget:
            return left, ts, True
        merged = {(d["numar"], d["institutie"], d["departament"]): d for d in left + right}
        return list(merged.values()), ts, left_capped or right_capped
    return r, ts, capped


def day(value, end=False):
    if value is None:
        return None
    try:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            raise ValueError
        date = datetime.date.fromisoformat(value)
    except ValueError as e:
        raise Failure(f"invalid date {value!r}, expected YYYY-MM-DD", "usage", 2) from e
    return f"{date}T23:59:59" if end else f"{date}T00:00:00"


INST_HELP = ("court as its WSDL enum value: the name without spaces or diacritics, place in capitals, e.g. TribunalulBUCURESTI, "
             "JudecatoriaCLUJNAPOCA, CurteadeApelBUCURESTI (full list: `justro nomenclator institutii`)")


def institutions(value):
    """--inst must be a WSDL Institutie value; the enum comes from the WSDL cached for a week (before any query is sent)."""
    if value is None:
        return None
    root, _ = call("WSDL", {}, 7 * 86400)
    valid = enum_values(root, "institutii")
    if value not in valid:
        close = [v for v in sorted(valid) if value.casefold() in v.casefold()][:10]
        raise Failure(f"--inst {value!r} is not a court in the WSDL" + (f"; close: {', '.join(close)}" if close else "; see `justro nomenclator`"), "usage", 2)
    return value


ROOT = []  # the top-level parser, for the hint of a usage error raised by a sub-parser


class Parser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **{"allow_abbrev": False, **kwargs})  # an abbreviation must never resolve to another flag

    def error(self, message):
        raise Failure(message, "usage", 2, next_step=hint(ROOT[0], sys.argv[1:], message) if ROOT else None)


def fields(value):
    return [f for f in value.split(",") if f]


def project(rows, wanted):
    known = {key for row in rows for key in row}
    for field in wanted or ():
        if rows and field not in known:
            close = difflib.get_close_matches(field, sorted(known), 1, 0.6)
            raise Failure(f"unknown field {field!r} in --fields", "usage", 2,
                          next_step=(f"Did you mean {close[0]!r}? " if close else "") + "The fields of this command's rows: " + ", ".join(sorted(known)) + ".")
    return [{field: row.get(field) for field in wanted} for row in rows] if wanted else rows


def stamp(t):
    return datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def doctor(live):
    """Offline state report (no tokens exist). --live makes one robots.txt request."""
    def info(path):
        return {"path": path, "exists": os.path.exists(path), **({"bytes": os.path.getsize(path), "modified_utc": stamp(os.path.getmtime(path))} if os.path.exists(path) else {})}
    robots = f"{HOME}/robots.txt"
    if live:
        robots_ok(URL, force=True)
    index = None
    if os.path.exists(f"{HOME}/cache.sqlite"):
        with closing(sqlite3.connect(f"file:{HOME}/cache.sqlite?mode=ro", uri=True)) as index_db:
            index = index_db.execute("select count(*), min(ts), max(ts) from c").fetchone()
    raw = [os.path.join(f"{HOME}/raw", n) for n in os.listdir(f"{HOME}/raw")] if os.path.isdir(f"{HOME}/raw") else []
    policy = None
    if os.path.exists(robots):
        rp = urllib.robotparser.RobotFileParser()
        rp.parse(open(robots, encoding="utf-8").read().splitlines())
        policy = {"fresh": time.time() - os.path.getmtime(robots) < 86400, "allows_service": rp.can_fetch(UA, URL), "crawl_delay": rp.crawl_delay(UA)}
    clock = f"{HOME}/request-clock"
    last = last_request(clock)
    return {"version": VERSION, "python": sys.version.split()[0], "requests": requests.__version__, "service": URL, "live_check": live,
            "home": HOME, "home_env": "JUSTRO_HOME" in os.environ,
            "config_names": ["JUSTRO_HOME"], "auth_source": "none", "secret_names": [], "credentials": "none: anonymous SOAP and web pages, no login, token or cookie",
            "cache": {**info(f"{HOME}/cache.sqlite"), "entries": index[0] if index else 0, "oldest_utc": index[1] if index else None, "newest_utc": index[2] if index else None,
                      "raw_files": len(raw), "raw_bytes": sum(os.path.getsize(f) for f in raw if os.path.exists(f)), "default_max_age_s": 86400},
            "robots": {**info(robots), "policy": policy, "note": "written on the first live request; a cache hit never reads it"},
            "request_clock": {**info(clock), "last_request_utc": stamp(last) if last else None, "seconds_since": round(time.time() - last) if last else None},
            "cooldown": cooling(COOLDOWN),
            "legislatie": {"service": lege.BASE, "robots": info(f"{HOME}/robots-legislatie.txt"),
                           "cooldown": cooling(f"{HOME}/cooldown-legislatie.json")},
            "exit_codes": EXIT_CODES}


def selftest(live, live_soap=False, *, warnings=None):
    checks = []

    def check(command, run):
        try:
            reason = run()
        except Failure as exc:
            row = {"command": command, "status": "fail", "reason": str(exc),
                   "error": exc.kind, "exit_code": exc.code}
            if exc.field is not None:
                row["field"] = exc.field
            checks.append(row)
            return False
        checks.append({"command": command, "status": "ok", "reason": reason})
        return True

    def catalogue():
        root, _ = call("WSDL", {}, 0)
        for kind in ENUMS:
            enum_values(root, kind)
        return f"{len(ENUMS)} enum families checked live"

    def diagnostics():
        data = doctor(live)
        return "robots.txt policy checked live" if data["live_check"] else "local configuration and cache checked"

    if live_soap:
        number = os.environ.get("JUSTRO_PROBE_CASE", "").strip()
        court = os.environ.get("JUSTRO_PROBE_COURT", "").strip()
        date = os.environ.get("JUSTRO_PROBE_DAY", "").strip()
        if not (number and court and date):
            raise Failure("set JUSTRO_PROBE_CASE, JUSTRO_PROBE_COURT and JUSTRO_PROBE_DAY for --live-soap",
                          "usage", 2)
        session_day = day(date)

    def case():
        rows, _ = call("CautareDosare", {"nr": number}, 0, warnings=warnings, attempts=1)
        if not any(row["numar"].casefold() == number.casefold() for row in rows):
            raise Failure("public case number did not match any returned row", "error", 4)
        return "public case number matched on live SOAP"

    def agenda():
        rows, _ = call("CautareSedinte", {"day": session_day, "inst": institutions(court)}, 0,
                       warnings=warnings, attempts=1)
        if not any(row["data"][:10] == date for row in rows):
            raise Failure("past agenda did not return any sessions for the requested date", "error", 4)
        return "past agenda matched on live SOAP"

    ready = check("doctor", diagnostics)
    if live:
        if ready:
            ready = check("nomenclator", catalogue)
        else:
            checks.append({"command": "nomenclator", "status": "fail", "reason": "live diagnostics failed"})
        for command, probe in (("dosar", case), ("sedinte", agenda)):
            if not live_soap or not ready:
                reason = "use --live-soap to enable read-only SOAP POST" if not live_soap else "an earlier live check failed"
                checks.append({"command": command, "status": "n.a.", "reason": reason})
            elif not check(command, probe) and checks[-1]["error"] == "blocked":
                ready = False
    else:
        root = ET.fromstring(
            f'<definitions xmlns="{WSDL.split("}")[0][1:]}"><types xmlns="{XSD[1:-1]}">'
            '<simpleType name="Institutie"><restriction><enumeration value="SampleCourt"/>'
            '</restriction></simpleType></types></definitions>'
        )
        check("nomenclator", lambda: f"{len(enum_values(root, 'institutii'))} synthetic court code checked")
        samples = {
            "CautareDosare": ("Dosar", "<numar>900001/999/2099</numar><data>2025-03-01T00:00:00</data>"
                             "<institutie>SampleCourt</institutie><dataModificare>2025-03-01T00:00:00</dataModificare>"
                             "<categorieCaz>Civil</categorieCaz><stadiuProcesual>Fond</stadiuProcesual>"),
            "CautareSedinte": ("Sedinta", "<data>2025-03-01T00:00:00</data><complet>C1</complet>"),
        }
        sample = ('<p>x</p><div class="search_result_item"><p><a href="/Public/DetaliiDocument/1">1. LEGE 1 01/01/2025</a></p><p>x</p></div><hr />'
                  '<div class="panel-footer"> 1 document(e) găsit(e) </div>')
        check("lege-search", lambda: f"{len(lege.parse_results(sample)[1])} synthetic act row checked")
        for op, (tag, fields) in samples.items():
            xml = (f'<Envelope xmlns="{SOAP[1:-1]}"><Body><{op}Response xmlns="{NS}">'
                   f'<{op}Result><{tag}>{fields}</{tag}></{op}Result></{op}Response></Body></Envelope>')
            command = "dosar" if tag == "Dosar" else "sedinte"
            check(command, lambda op=op, xml=xml, tag=tag: f"{len(parse_response(op, xml, warnings))} synthetic {tag} row checked")
    return {"live": live, "checks": checks}


LIMIT = 200  # default row cap of dosar and sedinte
EXIT_CODES = {"0": "ok (outcome ok, empty, not_found or truncated)", "1": "local failure", "2": "usage (also an --inst that is not in the WSDL)", "3": "not used: the service has no credentials, so a 401/403 is exit 5",
              "4": "upstream: network or 5xx after retries (retryable true), SOAP fault (not retried, retryable false), response drift",
              "5": "blocked: 401/403, 429 (Retry-After honoured) or challenge write cooldown.json, which stops every later run until it ends; a robots.txt refusal writes none and is re-read when the 24 h robots cache expires"}


NOTES = r"""

Using it:
- Court codes come from `nomenclator institutii` (also category, stage and document codes). `dosar --nr 123/45/2024 --json` (--inst limits it to a court; also --parte, --obiect, --from/--to); `sedinte 2026-01-15 --inst COURT_CODE --json`.
- The service cuts very large result sets: add --split. Output stops at a row cap unless --all or --split; --fields numar,stadiu trims rows. A run has a request cap (higher with --all), then next_cursor: pass it to --cursor (--split: a start date; lege-search: a result page); --dry-run prints the estimate.
- Laws: `lege-search --type LEGE --number 287/2009` (also --title, --text with --and/--or, --in-force-on, --issuer; names or ids from `lege-nomenclator`). `lege-get ID --text`: --at YYYY-MM-DD gives the version in force that day, --out FILE saves the whole text. The text is cut unless --max-chars 0: never search a truncated answer as if it were the whole act. A law that publishes a code is followed to the code (followed_from is the id asked for, id the act read). The text is informative; only the printed Monitorul Oficial is authentic.
- Cite source_url, source_op and retrieved_utc. An empty result means absent from the returned records.
- `selftest` is offline, --live sends GETs. Exit 5: refused or cooling down; check `doctor` and stop until it ends.
- Read ok, outcome, exit_code and next_step, not the message text. A wrong flag exits 2 with the corrected command.
- In a pipe use `set -o pipefail`; never `| head -c` the JSON: use jq or --limit."""


def run():
    common = Parser(add_help=False, argument_default=argparse.SUPPRESS)  # also valid after the subcommand; SUPPRESS keeps a value given before it
    common.add_argument("--json", action="store_true", help="JSON envelope on stdout (default: text)")
    common.add_argument("--fresh", action="store_true", help="ignore the cache (same as --max-age 0)")
    common.add_argument("--max-age", type=int, help="cache freshness in seconds (default 86400)")
    ap = Parser(parents=[common], description="Read-only client for portalquery.just.ro (dosare and court sessions). Data is sparse before about 2018 (see README). --json, --fresh and --max-age work before or after the command.", formatter_class=argparse.RawDescriptionHelpFormatter,
                epilog="Exit codes: 0 ok, 1 local failure, 2 usage, 3 not used, 4 upstream (network/5xx retryable, SOAP fault), 5 blocked (403/429/challenge with cool-down; robots.txt refusal without). Cache: $JUSTRO_HOME or ${XDG_DATA_HOME:-~/.local/share}/justro-cli." + NOTES)
    ROOT[:] = [ap]
    sub = ap.add_subparsers(dest="cmd", required=True, parser_class=Parser)
    d = sub.add_parser("dosar", parents=[common], help="search by number, party name, object and/or date windows; >=1000 hits are truncated by the service, use --split")
    d.add_argument("--nr", "--number", "--numar", help="court case reference (N/COURT/YYYY)")
    d.add_argument("--parte", help="optional party-name substring filter")
    d.add_argument("--obiect", help="case object (subject) text")
    d.add_argument("--inst", help=f"{INST_HELP}; omit for a national search")
    d.add_argument("--from", dest="start", help="YYYY-MM-DD (dosar registration date)")
    d.add_argument("--to", dest="stop", help="YYYY-MM-DD, inclusive")
    d.add_argument("--modified-from", dest="mstart", help="YYYY-MM-DD last-modified window (CautareDosare2)")
    d.add_argument("--modified-to", dest="mstop", help="YYYY-MM-DD, inclusive")
    d.add_argument("--split", action="store_true", help="split bounded registration or modification date windows when capped")
    d.add_argument("--limit", "--amount", "--count", "--max", type=int, help=f"keep at most N (>= 1) dosare (default {LIMIT}, none with --all or --split); with --split, stop splitting once N are in (outcome truncated)")
    d.add_argument("--all", "--all-pages", action="store_true", help=f"no row cap and a run budget of {CAP_ALL} requests instead of {CAP}")
    d.add_argument("--cursor", help="with --split: resume at the next_cursor of a cut-off run (YYYY-MM-DD, the start of the first window not read)")
    d.add_argument("--dry-run", action="store_true", help="send nothing; print the estimated and the maximum request count")
    d.add_argument("--fields", type=fields, metavar="A,B", help="keep only these keys of each dosar (for example numar,institutie,stadiu)")
    s = sub.add_parser("sedinte", parents=[common], help="court sessions of one day: department, panel, hour and the dosare listed (no parties)")
    s.add_argument("day", help="YYYY-MM-DD")
    s.add_argument("--inst", required=True, help=INST_HELP)
    s.add_argument("--limit", "--amount", "--count", "--max", type=int, help=f"keep at most N (>= 1) sessions (default {LIMIT}; outcome truncated)")
    s.add_argument("--all", "--all-pages", action="store_true", help="no row cap (one request either way)")
    s.add_argument("--fields", type=fields, metavar="A,B", help="keep only these keys of each session")
    n = sub.add_parser("nomenclator", parents=[common], help="valid values of the service's enums, read from the WSDL")
    n.add_argument("kind", nargs="?", choices=ENUMS, default="institutii")
    ls = sub.add_parser("lege-search", parents=[common], help="search legislatie.just.ro (laws, decisions, orders...) by title, text, type, number, dates, issuer, publication")
    ls.add_argument("--title", help="words in the title; * = any letters, ? = one letter, quotes = exact phrase")
    ls.add_argument("--text", help="words in the text of the act (same wildcards)")
    ls.add_argument("--and", dest="and_", action="append", metavar="TERM", help="another text term that must also appear (repeatable; at most 3 with --or)")
    ls.add_argument("--or", dest="or_", action="append", metavar="TERM", help="another text term that may appear instead (repeatable)")
    ls.add_argument("--type", help="document type: id or name (LEGE, HOTARARE, ORDIN, ...; list: `justro lege-nomenclator types`)")
    ls.add_argument("--number", help="document number, N or N/YYYY (the year is the signing year)")
    ls.add_argument("--issued-from", help="signed on or after YYYY-MM-DD")
    ls.add_argument("--issued-to", help="signed on or before YYYY-MM-DD")
    ls.add_argument("--published-in", help="id or name: Monitorul Oficial, Buletinul Oficial, ... (`lege-nomenclator publications`)")
    ls.add_argument("--published-number", help="issue number of the publication")
    ls.add_argument("--published-from", help="published on or after YYYY-MM-DD")
    ls.add_argument("--published-to", help="published on or before YYYY-MM-DD")
    ls.add_argument("--in-force-on", help="only acts in force on YYYY-MM-DD")
    ls.add_argument("--issuer", help="issuing body: id or name (`lege-nomenclator issuers`); also lists 'other acts by this issuer'")
    ls.add_argument("--limit", "--amount", "--count", "--max", type=int, help="keep at most N acts (default 50; the site returns 10 per request)")
    ls.add_argument("--all", "--all-pages", action="store_true", help=f"no row cap and a run budget of {CAP_ALL} requests instead of {CAP}")
    ls.add_argument("--cursor", help="resume at the next_cursor of a cut-off run (the next result page)")
    ls.add_argument("--dry-run", action="store_true", help="send nothing; print the estimated and the maximum request count")
    ls.add_argument("--fields", type=fields, metavar="A,B", help="keep only these keys of each act (id,label,type,number,date,issuer,published_in,in_force_from,summary,url)")
    lg = sub.add_parser("lege-get", parents=[common], help="one act of legislatie.just.ro: title, issuer, publication, consolidation history and (with --text) its text")
    lg.add_argument("id", help="act id from `lege-search` or a version id from this command")
    lg.add_argument("--at", help="the consolidated version in force on YYYY-MM-DD (the latest version on or before it)")
    lg.add_argument("--base", action="store_true", help="the base form as published, not the consolidated one")
    lg.add_argument("--text", action="store_true", help="include the act text")
    lg.add_argument("--max-chars", type=int, default=20000, help="with --text: cut the text at N characters (default 20000, 0 = all); a cut answer says TRUNCATED")
    lg.add_argument("--out", help="save the whole text to this new file")
    ll = sub.add_parser("lege-links", parents=[common], help="how acts relate: amended by (suferite), amends (induse), refers to (refera), referred by (referit)")
    ll.add_argument("id", help="act id: the base act id from `lege-search`, or `id_act` from `lege-get` for a consolidated version")
    ll.add_argument("--kind", choices=list(lege.REL_KINDS), action="append", help="one relation (repeatable; default all four)")
    ll.add_argument("--section", help="only rows about this article, e.g. 'ART. 35'")
    ln = sub.add_parser("lege-nomenclator", parents=[common], help="catalogues of legislatie.just.ro: document types, publications, issuers")
    ln.add_argument("kind", nargs="?", choices=list(lege.NOMENCLATORS), default="types")
    sub.add_parser("lege-latest", parents=[common], help="latest acts published in Monitorul Oficial and the main codes (the portal's home page)")
    o = sub.add_parser("doctor", parents=[common], help="offline state report: cache, robots.txt, request clock (no network unless --live)")
    o.add_argument("--live", action="store_true", help="make one robots.txt request")
    t = sub.add_parser("selftest", parents=[common], help="check all readers with synthetic samples or live GETs")
    t.add_argument("--live", action="store_true", help="check diagnostics and enum catalogue with public GETs")
    t.add_argument("--live-soap", action="store_true", help="with --live, check caller-configured case and agenda reads via SOAP POST")
    a = ap.parse_args(namespace=argparse.Namespace(json=False, fresh=False, max_age=86400))  # not set_defaults: it would rewrite the shared parent actions
    j, age = a.json, 0 if a.fresh else a.max_age
    if age < 0:
        raise Failure("--max-age must be >= 0", "usage", 2)
    limit = getattr(a, "limit", None)
    if limit is not None and limit < 1:
        raise Failure("--limit must be >= 1", "usage", 2)
    if limit is None and a.cmd in ("dosar", "sedinte") and not (a.all or getattr(a, "split", False)):
        limit = LIMIT  # bounded by default; --all or --split asks for everything
    warnings = []
    BUDGET.update(cap=CAP_ALL if getattr(a, "all", False) else CAP, used=0)
    RESUME.clear()
    if a.cmd.startswith("lege-"):
        lege.J = sys.modules[__name__]
        if a.cmd == "lege-search":
            if limit is None:
                limit = None if a.all else 50
            page = 1
            if a.cursor is not None:
                if not re.fullmatch(r"[1-9]\d{0,5}", a.cursor):
                    raise Failure(f"--cursor {a.cursor!r} is not a page number from a previous next_cursor", "usage", 2)
                page = int(a.cursor)
            filters = {k: getattr(a, k, None) for k in ("title", "text", "type", "number", "issued_from", "issued_to", "published_in", "published_number", "published_from", "published_to", "in_force_on", "issuer")}
            if a.dry_run:  # an upper bound: the rows wanted at 10 per request, or the whole budget when there is no row cap
                pages = min(-(-limit // lege.PER_PAGE) if limit else BUDGET["cap"], BUDGET["cap"])
                out(True, {"dry_run": True, "estimated_requests": pages, "max_requests": BUDGET["cap"], "requests": 0, "next_cursor": None}, json_out=j, outcome="preview")
            data = lege.search({**filters, "and": a.and_, "or": a.or_}, None if a.all else limit, age, page)
            data["acte"] = project(data["acte"], a.fields)
            out(True, data, json_out=j, outcome="truncated" if data["truncated"] else "ok" if data["acte"] else "empty")
        elif a.cmd == "lege-get":
            if a.max_chars < 0:
                raise Failure("--max-chars must be >= 0", "usage", 2)
            if a.out:
                a.out = os.path.abspath(a.out)
                if os.path.exists(a.out):
                    raise Failure(f"--out {a.out} already exists; give a new file", "usage", 2)
            data = lege.act(a.id, base=a.base, at=a.at, include_text=a.text, max_chars=a.max_chars, out=a.out, max_age=age)
            if j and data.get("truncated"):  # text mode prints it in show()
                print(data["note"], file=sys.stderr)
            out(True, data, json_out=j, outcome="truncated" if data.get("truncated") else "ok")
        elif a.cmd == "lege-links":
            data = lege.relations(a.id, a.kind or list(lege.REL_KINDS), a.section, age)
            out(True, data, json_out=j, outcome="ok" if sum(data["counts"].values()) else "empty")
        elif a.cmd == "lege-nomenclator":
            out(True, lege.nomenclator(a.kind, age), json_out=j)
        else:
            out(True, lege.latest(age), json_out=j)
    if a.cmd == "selftest":
        if a.live_soap and not a.live:
            raise Failure("--live-soap requires --live", "usage", 2)
        data = selftest(a.live, a.live_soap, warnings=warnings)
        failed = next((check for check in data["checks"] if check["status"] == "fail"), None)
        if failed:
            out(False, data, {"code": failed["error"], "message": failed["reason"]},
                code=failed["exit_code"], json_out=j, warnings=warnings)
        out(True, data, json_out=j, warnings=warnings)
    if a.cmd == "doctor":
        out(True, doctor(a.live), json_out=j)
    if a.cmd == "nomenclator":
        kind = a.kind
        root, ts = call("WSDL", {}, age)
        out(True, {"queried_utc": ts, "retrieved_utc": ts, "source_url": URL + "?WSDL", "kind": kind, "truncated": False, "next_cursor": None, "values": enum_values(root, kind)}, json_out=j)
    if a.cmd == "dosar":
        if not (a.nr or a.parte or a.obiect or a.start or a.stop or a.mstart or a.mstop):
            raise Failure("give --nr, --parte, --obiect or a date window", "usage", 2)
        for start, stop in ((a.start, a.stop), (a.mstart, a.mstop)):
            if start and stop and day(start) > day(stop):
                raise Failure("the window starts after it ends", "usage", 2)
        p = {"nr": a.nr, "obiect": a.obiect, "parte": a.parte, "start": day(a.start), "stop": day(a.stop, True), "mstart": day(a.mstart), "mstop": day(a.mstop, True)}
        if a.split and window(p):
            RESUME["key"] = window(p)[0]
        if a.cursor is not None:
            if not RESUME:
                raise Failure("--cursor resumes a --split run over a date window (--from/--to or --modified-from/--modified-to)", "usage", 2)
            key, end = window(p)
            first, p[key] = p[key], day(a.cursor)
            if not first <= p[key] <= p[end]:
                raise Failure(f"--cursor {a.cursor} is outside the window", "usage", 2)
        if a.dry_run:  # one request, or the whole budget while --split halves capped windows
            out(True, {"dry_run": True, "estimated_requests": BUDGET["cap"] if a.split else 1, "max_requests": BUDGET["cap"], "requests": 0, "next_cursor": None}, json_out=j, outcome="preview")
        try:
            r, ts, capped = search({**p, "inst": institutions(a.inst)}, age, a.split, limit, warnings=warnings)
        except Budget as e:
            if "cursor" in RESUME:
                e.next_step = f"run again with --cursor {RESUME['cursor']} (the windows read so far are cached), or pass --all"
            raise
        if limit and len(r) > limit:
            r, capped = r[:limit], True
            RESUME.pop("cursor", None)  # it would skip the rows cut here
        # not_found = a lookup by number matched nothing; empty = a search matched nothing. Neither proves the dosar does not exist (README: sparse before 2018).
        r = project(r, a.fields)
        outcome = "truncated" if capped else "ok" if r else "not_found" if a.nr else "empty"
        data = {"queried_utc": ts, "retrieved_utc": ts, "source_url": URL, "count": len(r), "truncated": capped, "next_cursor": RESUME.get("cursor"), "requests": BUDGET["used"], "dosare": r}
        if not r:
            data["note"] = "no match in the portal; the portal is sparse before about 2018, so this does not prove there is no dosar"
        out(True, data, json_out=j, outcome=outcome, warnings=warnings)
    session_day = day(a.day)
    records, ts = call("CautareSedinte", {"day": session_day, "inst": institutions(a.inst)}, age, warnings=warnings)
    r = [{**x, "source_url": URL, "source_op": "CautareSedinte", "retrieved_utc": ts} for x in records]
    # shortcut: the 1000-row cap is only documented for dosare; no day/court seen reaches it (max 161 sessions, 1130 listed dosare), and a day plus a court cannot be split further
    capped = len(r) >= 1000 or bool(limit and len(r) > limit)
    r = project(r[:limit] if limit else r, a.fields)
    out(True, {"queried_utc": ts, "retrieved_utc": ts, "source_url": URL, "count": len(r), "truncated": capped, "next_cursor": None, "sedinte": r}, json_out=j, outcome="truncated" if capped else "ok" if r else "empty", warnings=warnings)


def main():
    try:
        run()
    except Failure as e:
        out(False, error={"message": str(e), "code": e.kind, "retryable": e.retryable, "next_step": e.next_step}, code=e.code, json_out="--json" in sys.argv)
    except Exception as e:  # noqa: BLE001 -- anything unexpected still gets the envelope
        out(False, error={"message": f"{type(e).__name__}: {e}", "code": "error"}, code=1, json_out="--json" in sys.argv)

    finally:
        if _db:
            _db.pop().close()


if __name__ == "__main__":
    main()
