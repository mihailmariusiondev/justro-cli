"""Offline tests: HTTP is faked, sockets are blocked by pytest-socket (--disable-socket)."""
import importlib
import json
import os
import pathlib
import re
import subprocess
import sys
import xml.etree.ElementTree as ET

import pytest
import requests  # noqa: F401  urllib3 probes IPv6 with a socket at import; do it before sockets are blocked

ROOT = pathlib.Path(__file__).resolve().parents[1]
FIX = ROOT / "tests" / "fixtures"


class Resp:
    def __init__(self, status=200, text="", headers=None):
        self.status_code, self.text, self.headers = status, text, headers or {}
        self.content = text.encode()

    def iter_content(self, size):
        yield self.content


@pytest.fixture
def cli(tmp_path, monkeypatch):
    monkeypatch.setenv("JUSTRO_HOME", str(tmp_path))
    monkeypatch.setenv("JUSTRO_PROBE_CASE", "900001/999/2099")
    monkeypatch.setenv("JUSTRO_PROBE_DAY", "2025-03-01")
    monkeypatch.setenv("JUSTRO_PROBE_COURT", "TribunalulBUCURESTI")
    sys.path.insert(0, str(ROOT))
    mod = importlib.reload(importlib.import_module("justro"))
    sys.path.remove(str(ROOT))
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    (tmp_path / "robots.txt").write_text("")  # fresh, allow-all robots: no robots request
    calls = []
    replies = {"post": [], "get": []}

    def fake(kind):
        def f(url, **kw):
            calls.append((kind, url))
            reply = replies[kind].pop(0)
            if not kw.get("stream"):  # requests then reads the body before it returns
                list(reply.iter_content(1))
            return reply
        return f
    monkeypatch.setattr(mod.requests, "post", fake("post"))
    monkeypatch.setattr(mod.requests, "get", fake("get"))

    def run(*argv, post=(), get=()):
        replies["post"][:], replies["get"][:] = list(post), list(get)
        monkeypatch.setattr(sys, "argv", ["justro", *argv])
        with pytest.raises(SystemExit) as e:
            mod.main()
        assert not mod._db
        return e.value.code

    run.__dict__.update(calls=calls, mod=mod, home=tmp_path)
    return run


def envelope(capsys):
    env = json.loads(capsys.readouterr().out)
    assert set(env) >= {"schema_version", "ok", "outcome", "exit_code", "data", "error"}
    if env["error"]:
        assert set(env["error"]) == {"code", "message", "retryable", "write_happened", "next_step"}
        assert env["error"]["write_happened"] is False
    return env


def test_live_request_refused_outside_a_mise_install(cli, monkeypatch, capsys):
    from cli_session import installed
    monkeypatch.setattr(installed, "INSTALLS", pathlib.Path("/nonexistent"))
    assert cli("--json", "dosar", "--nr", "900001/999/2099", post=[Resp(text=(FIX / "dosar.xml").read_text())]) == 1
    assert cli.calls == [] and "not from a mise install" in envelope(capsys)["error"]["message"]


def test_success_parses_fixture(cli, capsys):
    assert cli("--json", "dosar", "--nr", "900001/999/2099", post=[Resp(text=(FIX / "dosar.xml").read_text())]) == 0
    env = envelope(capsys)
    assert (env["ok"], env["outcome"], env["exit_code"]) == (True, "ok", 0)
    d = env["data"]["dosare"][0]
    assert d["numar"] == "900001/999/2099" and d["institutie"] == "TribunalulBUCURESTI"
    assert [p["nume"] for p in d["parti"]] == ["EXAMPLE ENERGY S.A.", "SAMPLE TRADING S.R.L."]
    assert d["sedinte"][0]["solutieSumar"] == "Admite cererea."  # invalid char reference stripped
    assert d["source_url"] and d["retrieved_utc"]


def test_cache_hit_sends_nothing(cli, capsys):
    cli("--json", "dosar", "--nr", "900001/999/2099", post=[Resp(text=(FIX / "dosar.xml").read_text())])
    capsys.readouterr()
    cli.calls.clear()
    assert cli("dosar", "--nr", "900001/999/2099", "--json") == 0 and cli.calls == []


def test_not_found_is_exit_0(cli, capsys):
    assert cli("--json", "dosar", "--nr", "999999/999/2099", post=[Resp(text=(FIX / "empty.xml").read_text())]) == 0
    assert envelope(capsys)["outcome"] == "not_found"


def test_usage_error(cli, capsys):
    assert cli("--json", "dosar") == 2
    assert envelope(capsys)["error"]["code"] == "usage" and cli.calls == []


def test_inst_checked_against_wsdl(cli, capsys):
    assert cli("--json", "dosar", "--parte", "Example Energy", "--inst", "Nowhere", get=[Resp(text=(FIX / "wsdl.xml").read_text())]) == 2
    assert envelope(capsys)["outcome"] == "usage"
    assert [c[0] for c in cli.calls] == ["get"]  # only the WSDL, no query sent


def test_a_block_that_says_retry_after_0_still_waits_a_minute(cli, capsys):
    assert cli("--json", "dosar", "--nr", "999999/999/2099", post=[Resp(429, headers={"Retry-After": "0"})]) == 5
    assert json.loads((cli.home / "cooldown.json").read_text())["until"] > cli.mod.time.time() + 50


@pytest.mark.parametrize("status", [401, 403, 429])
def test_auth_and_rate_limit_block_with_cooldown(cli, capsys, monkeypatch, status):
    # no credentials exist, so 401/403 map to blocked (exit 5), like 429
    assert cli("--json", "dosar", "--nr", "999999/999/2099", post=[Resp(status, headers={"Retry-After": "120"})]) == 5
    env = envelope(capsys)
    assert env["outcome"] == "blocked" and env["error"]["retryable"] is False
    assert json.loads((cli.home / "cooldown.json").read_text())["until"] > 0
    cli.calls.clear()
    assert cli("--json", "dosar", "--nr", "900001/999/2099") == 5 and cli.calls == []  # durable cool-down, nothing sent
    assert "justro doctor --json" in envelope(capsys)["error"]["next_step"]
    assert cli("doctor", "--json") == 0 and cli.calls == []
    cool = envelope(capsys)["data"]["cooldown"]
    assert cool["active"]
    monkeypatch.setattr(cli.mod.time, "time", lambda: cool["until"] + 1)
    assert cli("--json", "dosar", "--nr", "900001/999/2099", post=[Resp(text=(FIX / "empty.xml").read_text())]) == 0
    assert envelope(capsys)["outcome"] == "not_found" and len(cli.calls) == 1


@pytest.mark.parametrize("damage", ["", '{"until": 1', "[]", '{"until": "soon", "until_utc": "x", "reason": "x"}', '{"until": NaN, "until_utc": "x", "reason": "x"}'])
@pytest.mark.parametrize("name,argv", [("cooldown.json", ("dosar", "--nr", "1/2/2026")), ("cooldown-legislatie.json", ("lege-latest",))])
def test_an_unreadable_cooldown_file_counts_as_a_block(cli, capsys, name, argv, damage):
    (cli.home / name).write_text(damage)
    assert cli("doctor", "--json") == 0
    data = envelope(capsys)["data"]
    assert (data if name == "cooldown.json" else data["legislatie"])["cooldown"]["active"]
    assert cli("--json", *argv) == 5 and cli.calls == []
    assert envelope(capsys)["outcome"] == "blocked"
    assert json.loads((cli.home / name).read_text())["until"] > cli.mod.time.time() + 3600  # it ends by itself


@pytest.mark.parametrize("damage", [b"", b"junk", b"\xff", b"NaN", b"inf", b"1e300"])
def test_a_damaged_clock_counts_as_a_request_just_now(cli, capsys, monkeypatch, damage):
    clock, waits = cli.home / "request-clock", []
    monkeypatch.setattr(cli.mod.time, "sleep", waits.append)
    clock.write_bytes(damage)
    assert cli("--json", "doctor") == 0
    assert envelope(capsys)["data"]["request_clock"]["seconds_since"] == 0
    assert cli("--json", "dosar", "--nr", "900001/999/2099", post=[Resp(text=(FIX / "dosar.xml").read_text())]) == 0
    assert waits == [pytest.approx(10, abs=1)] and float(clock.read_text()) <= cli.mod.time.time()


def test_the_first_run_does_not_wait(cli, monkeypatch):
    waits = []
    monkeypatch.setattr(cli.mod.time, "sleep", waits.append)
    assert cli("--json", "dosar", "--nr", "900001/999/2099", post=[Resp(text=(FIX / "dosar.xml").read_text())]) == 0
    assert waits == [0]


def test_a_cooldown_with_an_end_of_zero_has_ended(cli, capsys):
    (cli.home / "cooldown.json").write_text('{"until": 0, "until_utc": "x", "reason": "x"}')
    assert cli("--json", "doctor") == 0
    assert envelope(capsys)["data"]["cooldown"]["active"] is False


CHALLENGE = '<!doctype html><title>Just a moment...</title><script src="/cdn-cgi/challenge-platform/x"></script>'


def test_robots_challenge_blocks_and_is_never_cached(cli, capsys):
    (cli.home / "robots.txt").unlink()
    assert cli("--json", "doctor", "--live", get=[Resp(200, CHALLENGE, {"cf-mitigated": "challenge"})]) == 5
    assert envelope(capsys)["outcome"] == "blocked"
    assert not (cli.home / "robots.txt").exists() and (cli.home / "cooldown.json").exists()


@pytest.mark.parametrize("status,text,headers", [(200, "<html>captcha</html>", {"cf-mitigated": "challenge"}),
                                                  (503, CHALLENGE, {}), (200, "<html>geo.captcha-delivery.com</html>", {})])
def test_data_challenge_blocks_without_retry(cli, capsys, status, text, headers):
    assert cli("--json", "dosar", "--nr", "999999/999/2099", post=[Resp(status, text, headers)]) == 5
    assert envelope(capsys)["outcome"] == "blocked" and len(cli.calls) == 1
    assert (cli.home / "cooldown.json").exists()


def test_upstream_5xx_retries_then_exit_4(cli, capsys):
    assert cli("--json", "dosar", "--nr", "999999/999/2099", post=[Resp(503)] * 4) == 4
    env = envelope(capsys)
    assert env["error"]["retryable"] is True and len(cli.calls) == 4


def test_soap_fault_not_retried(cli, capsys):
    assert cli("--json", "dosar", "--nr", "999999/999/2099", post=[Resp(500, (FIX / "fault.xml").read_text())]) == 4
    assert envelope(capsys)["outcome"] == "soap_fault" and len(cli.calls) == 1


@pytest.mark.parametrize("flag", ["--lim", "--js"])
def test_abbreviated_flags_rejected(cli, capsys, flag):
    assert cli("dosar", "--nr", "1/2/2026", flag, *["1"] * (flag == "--lim"), "--json", "--dry-run") == 2
    assert flag in envelope(capsys)["error"]["message"]


def test_doctor_offline(cli, capsys):
    assert cli("--json", "doctor") == 0 and cli.calls == []
    data = envelope(capsys)["data"]
    assert data["home"] == str(cli.home) and set(data["exit_codes"]) == {"0", "1", "2", "3", "4", "5"}
    assert data["config_names"] == ["JUSTRO_HOME"]
    assert data["auth_source"] == "none" and data["secret_names"] == []


def test_no_write_verbs(cli, capsys):
    help_text = subprocess.run([sys.executable, str(ROOT / "justro.py"), "--help"], capture_output=True, text=True).stdout
    commands = set(re.findall(r"\{([^}]+)\}", help_text)[0].split(","))
    assert commands == {"dosar", "sedinte", "nomenclator", "doctor", "selftest", "lege-search", "lege-get", "lege-links", "lege-nomenclator", "lege-latest"}


def test_every_command_has_help():
    for cmd in ("dosar", "sedinte", "nomenclator", "doctor", "selftest", "lege-search", "lege-get", "lege-links", "lege-nomenclator", "lege-latest"):
        r = subprocess.run([sys.executable, str(ROOT / "justro.py"), cmd, "--help"], capture_output=True, text=True)
        assert r.returncode == 0 and "usage:" in r.stdout


def test_sedinte_and_optional_fields(cli, capsys):
    wsdl = (FIX / "wsdl.xml").read_text()
    xml = (FIX / "sedinte.xml").read_text()
    argv = ["sedinte", "2025-03-01", "--inst", "TribunalulBUCURESTI"]
    assert cli("--json", *argv, post=[Resp(text=xml)], get=[Resp(text=wsdl)]) == 0
    data = envelope(capsys)["data"]
    assert data["count"] == 1 and data["sedinte"][0]["dosare"][0]["numar"] == "900001/999/2099"
    assert (data["truncated"], data["next_cursor"]) == (False, None)
    assert cli(*argv) == 0
    assert "900001/999/2099" in capsys.readouterr().out


def test_modified_search_maps_to_second_operation(cli, capsys):
    xml = (FIX / "dosar.xml").read_text().replace("CautareDosare", "CautareDosare2")
    assert cli("--json", "dosar", "--modified-from", "2025-03-01", post=[Resp(text=xml)]) == 0
    assert envelope(capsys)["data"]["dosare"][0]["source_op"] == "CautareDosare2"


@pytest.mark.parametrize("mutate, expected", [
    (lambda xml: xml.replace("<numar>", "<number>").replace("</numar>", "</number>"), "numar"),
    (lambda xml: xml.replace("CautareDosareResult", "Results"), "CautareDosareResult"),
    (lambda xml: xml.replace("<Dosar>", "<Row>").replace("</Dosar>", "</Row>"), "Dosar"),
    (lambda xml: "<html>Error</html>", "CautareDosareResponse"),
    (lambda xml: "<", "XML"),
])
def test_response_drift_names_field_and_command(cli, capsys, mutate, expected):
    xml = mutate((FIX / "dosar.xml").read_text())
    assert cli("--json", "dosar", "--nr", "900001/999/2099", post=[Resp(text=xml)]) == 4
    err = envelope(capsys)["error"]
    assert err["code"] == "drift" and "dosar" in err["message"] and expected in err["message"]
    assert "named field" in err["next_step"] and err["retryable"] is False
    assert not list((cli.home / "raw").iterdir()) and len(cli.calls) == 1


def test_cached_response_also_validated(cli, capsys):
    xml = (FIX / "dosar.xml").read_text()
    flags = ["--json", "dosar", "--nr", "900001/999/2099"]
    assert cli(*flags, post=[Resp(text=xml)]) == 0
    capsys.readouterr()
    entry, = (cli.home / "raw").glob("*.xml")
    entry.write_text(xml.replace("dataModificare>", "oldField>"))
    cli.calls.clear()
    assert cli(*flags) == 4 and cli.calls == []
    assert "dataModificare" in envelope(capsys)["error"]["message"]


def test_malformed_optional_field_is_warning(cli, capsys):
    xml = (FIX / "dosar.xml").read_text().replace("pretentii", "<invalid/>")
    assert cli("--json", "dosar", "--nr", "900001/999/2099", post=[Resp(text=xml)]) == 0
    output = capsys.readouterr()
    env = json.loads(output.out)
    assert env["data"]["dosare"][0]["obiect"] is None
    assert "dosar: CautareDosare.0.obiect changed" in env["warnings"]
    assert output.err == ""  # 2>&1 must stay one JSON object
    assert cli("dosar", "--nr", "900001/999/2099") == 0
    assert "warning: dosar: CautareDosare.0.obiect changed" in capsys.readouterr().err


def test_wsdl_enum_drift(cli, capsys):
    wsdl = (FIX / "wsdl.xml").read_text().replace("value=", "renamed=")
    assert cli("--json", "nomenclator", get=[Resp(text=wsdl)]) == 4
    err = envelope(capsys)["error"]
    assert err["code"] == "drift" and "nomenclator: WSDL.Institutie.enumeration.value" in err["message"]


def test_network_next_step_is_connectivity_check(cli, capsys, monkeypatch):
    attempts = []

    def offline(*args, **kwargs):
        attempts.append(args)
        raise requests.ConnectionError("synthetic reset")

    with monkeypatch.context() as patch:
        patch.setattr(cli.mod.requests, "post", offline)
        assert cli("--json", "dosar", "--nr", "900001/999/2099") == 4
        error = envelope(capsys)["error"]
        assert error["code"] == "network" and error["retryable"] and len(attempts) == 4
        assert "justro doctor --live" in error["next_step"] and "test the connection" in error["next_step"]
    assert cli("doctor", "--live", "--json", get=[Resp()]) == 0
    assert envelope(capsys)["data"]["live_check"]


def test_robots_next_step_names_cached_policy(cli, capsys):
    (cli.home / "robots.txt").write_text("User-agent: *\nDisallow: /query.asmx\n")
    assert cli("--json", "nomenclator") == 5 and cli.calls == []
    error = envelope(capsys)["error"]
    assert "24-hour robots.txt cache" in error["next_step"]
    assert cli("doctor", "--json") == 0
    data = envelope(capsys)["data"]
    assert not data["robots"]["policy"]["allows_service"] and data["cooldown"] is None


def test_offline_selftest_all_readers(cli, capsys):
    assert cli("selftest", "--json") == 0 and cli.calls == []
    checks = envelope(capsys)["data"]["checks"]
    assert {check["command"]: check["status"] for check in checks} == {
        "doctor": "ok", "nomenclator": "ok", "lege-search": "ok", "dosar": "ok", "sedinte": "ok",
    }


def test_live_selftest_only_gets_and_preserves_block_exit(cli, capsys):
    assert cli("--json", "selftest", "--live", get=[Resp(429)]) == 5
    checks = envelope(capsys)["data"]["checks"]
    assert [check["status"] for check in checks] == ["fail", "fail", "n.a.", "n.a."]
    assert cli.calls == [("get", cli.mod.URL.rsplit("/", 1)[0] + "/robots.txt")]


def test_live_selftest_default_posts_nothing(cli, capsys):
    assert cli("--json", "selftest", "--live", get=[Resp(), Resp(text=(FIX / "wsdl.xml").read_text())]) == 0
    checks = envelope(capsys)["data"]["checks"]
    assert [row["status"] for row in checks] == ["ok", "ok", "n.a.", "n.a."]
    assert [kind for kind, _ in cli.calls] == ["get", "get"]


@pytest.mark.parametrize("flags", [("--live-soap",), ("--live", "--live-so")])
def test_soap_opt_in_requires_live_and_full_flag(cli, capsys, flags):
    assert cli("--json", "selftest", *flags) == 2
    assert envelope(capsys)["outcome"] == "usage" and cli.calls == []


@pytest.mark.parametrize("name", ["JUSTRO_PROBE_CASE", "JUSTRO_PROBE_COURT", "JUSTRO_PROBE_DAY"])
def test_live_soap_requires_explicit_probe_data(cli, capsys, monkeypatch, name):
    monkeypatch.delenv(name)
    assert cli("--json", "selftest", "--live", "--live-soap") == 2
    assert name in envelope(capsys)["error"]["message"]
    assert cli.calls == []


def test_live_soap_rejects_malformed_day_before_http(cli, capsys, monkeypatch):
    monkeypatch.setenv("JUSTRO_PROBE_DAY", "yesterday")
    assert cli("--json", "selftest", "--live", "--live-soap") == 2
    assert "expected YYYY-MM-DD" in envelope(capsys)["error"]["message"]
    assert cli.calls == []


def test_live_soap_checks_fresh_soap_with_pacing(cli, capsys, monkeypatch):
    now = [cli.mod.time.time()]
    monkeypatch.setattr(cli.mod.time, "time", lambda: now[0])
    monkeypatch.setattr(cli.mod.time, "sleep", lambda seconds: now.__setitem__(0, now[0] + seconds))
    starts, sent = [], []
    for method in ("get", "post"):
        original = getattr(cli.mod.requests, method)

        def record(url, *, original=original, **kw):
            starts.append(now[0])
            if "data" in kw:
                sent.append((kw["headers"]["SOAPAction"], kw["data"].decode()))
            return original(url, **kw)

        monkeypatch.setattr(cli.mod.requests, method, record)
    case = (FIX / "dosar.xml").read_text()
    agenda = (FIX / "sedinte.xml").read_text()
    wsdl = (FIX / "wsdl.xml").read_text()
    for _ in range(2):  # the second run must bypass the populated cache too
        assert cli("--json", "selftest", "--live", "--live-soap",
                   get=[Resp(), Resp(text=wsdl)], post=[Resp(text=case), Resp(text=agenda)]) == 0
        assert [row["status"] for row in envelope(capsys)["data"]["checks"]] == ["ok"] * 4
    assert [kind for kind, _ in cli.calls] == ["get", "get", "post", "post"] * 2
    assert all(b - a >= 10 for a, b in zip(starts, starts[1:], strict=False))
    assert [action for action, _ in sent] == ['"portalquery.just.ro/CautareDosare"', '"portalquery.just.ro/CautareSedinte"'] * 2
    assert "<numarDosar>900001/999/2099</numarDosar>" in sent[0][1]
    assert "<dataSedinta>2025-03-01T00:00:00</dataSedinta><institutie>TribunalulBUCURESTI</institutie>" in sent[1][1]


def test_live_soap_stops_on_block_and_honors_cooldown(cli, capsys):
    args = ("--json", "selftest", "--live", "--live-soap")
    wsdl = (FIX / "wsdl.xml").read_text()
    assert cli(*args, get=[Resp(), Resp(text=wsdl)], post=[Resp(403)]) == 5
    checks = envelope(capsys)["data"]["checks"]
    assert [(row["command"], row["status"]) for row in checks][-2:] == [("dosar", "fail"), ("sedinte", "n.a.")]
    assert [kind for kind, _ in cli.calls] == ["get", "get", "post"]
    cli.calls.clear()
    assert cli(*args) == 5 and cli.calls == []
    assert "cooling down until" in envelope(capsys)["error"]["message"]


def test_live_soap_empty_results_fail_known_answer_checks(cli, capsys):
    wsdl = (FIX / "wsdl.xml").read_text()
    case = (FIX / "empty.xml").read_text()
    agenda = case.replace("CautareDosare", "CautareSedinte")
    assert cli("--json", "selftest", "--live", "--live-soap",
               get=[Resp(), Resp(text=wsdl)], post=[Resp(text=case), Resp(text=agenda)]) == 4
    checks = envelope(capsys)["data"]["checks"]
    assert [row["status"] for row in checks] == ["ok", "ok", "fail", "fail"]
    assert "did not match" in checks[2]["reason"] and "did not return" in checks[3]["reason"]


def test_selftest_drift_row_names_reader_and_field(cli, capsys):
    wsdl = (FIX / "wsdl.xml").read_text()
    case = (FIX / "dosar.xml").read_text().replace("numar>", "renamed>")
    agenda = (FIX / "sedinte.xml").read_text()
    assert cli("--json", "selftest", "--live", "--live-soap",
               get=[Resp(), Resp(text=wsdl)], post=[Resp(text=case), Resp(text=agenda)]) == 4
    row = envelope(capsys)["data"]["checks"][2]
    assert row["command"] == "dosar" and row["field"] == "0.numar" and row["error"] == "drift"
    assert "numar" in row["reason"]


@pytest.mark.parametrize("replacement", [
    "", '<dataPronuntare xsi:nil="true"/>', "<dataPronuntare/>",
    "<dataPronuntare><unexpected/></dataPronuntare>",
])
def test_optional_variants_warn_and_keep_case(cli, capsys, replacement):
    xml = (FIX / "dosar.xml").read_text()
    xml = re.sub(r"<dataPronuntare>[^<]+</dataPronuntare>", replacement, xml)
    xml = xml.replace("</Dosar>", "<futureField>new value</futureField></Dosar>")
    assert cli("--json", "dosar", "--nr", "900001/999/2099", post=[Resp(text=xml)]) == 0
    env = envelope(capsys)
    assert env["data"]["count"] == 1
    assert any(re.search(r"(0|\*)\.sedinte\.(0|\*)\.dataPronuntare", warning) for warning in env["warnings"])


def test_missing_optional_field_warns_once_per_field(cli, capsys):
    xml = (FIX / "dosar.xml").read_text()
    xml = re.sub(r"<dataPronuntare>[^<]+</dataPronuntare>", "", xml)
    dosar = re.findall(r"<Dosar>.*?</Dosar>", xml, re.S)[0]
    xml = xml.replace(dosar, dosar * 3, 1)
    assert cli("--json", "dosar", "--nr", "900001/999/2099", post=[Resp(text=xml)]) == 0
    env = envelope(capsys)
    hits = [w for w in env["warnings"] if "dataPronuntare" in w]
    assert len(hits) == 1 and "*.sedinte.*.dataPronuntare" in hits[0] and "rows" in hits[0]


@pytest.mark.parametrize("tag", ["DosarSedinta", "DosarParte"])
def test_a_renamed_list_is_drift_not_an_empty_list(cli, capsys, tag):
    xml = (FIX / "dosar.xml").read_text()
    assert f"<{tag}>" in xml
    xml = xml.replace(f"<{tag}>", "<Renamed>").replace(f"</{tag}>", "</Renamed>")
    assert cli("--json", "dosar", "--nr", "900001/999/2099", post=[Resp(text=xml)]) == 4
    assert envelope(capsys)["error"]["code"] == "drift"


def test_cache_hit_and_the_text_next_step(cli, capsys):
    ask = ("--json", "dosar", "--nr", "900001/999/2099")
    assert cli(*ask, post=[Resp(text=(FIX / "dosar.xml").read_text())]) == 0
    assert envelope(capsys)["data"]["cache_hit"] is False
    assert cli(*ask) == 0
    assert envelope(capsys)["data"]["cache_hit"] is True
    assert cli("dosar", "--nrr", "900001/999/2099") == 2
    assert "--nr 900001/999/2099" in capsys.readouterr().err


def test_a_full_single_day_says_it_cannot_be_split(cli, capsys):
    xml = (FIX / "dosar.xml").read_text()
    row = re.findall(r"<Dosar>.*</Dosar>", xml, re.S)[0]
    assert cli("--json", "dosar", "--from", "2026-01-05", "--to", "2026-01-05", "--split", post=[Resp(text=xml.replace(row, row * 1000))]) == 0
    env = envelope(capsys)
    assert env["data"]["truncated"] and any("on 2026-01-05" in w and "--inst" in w for w in env["warnings"])


def test_wrong_type_array_is_drift(cli, capsys):
    xml = (FIX / "sedinte.xml").read_text()
    xml = re.sub(r"<dosare>.*?</dosare>", "<dosare><BadShape/></dosare>", xml, flags=re.S)
    assert cli("--json", "sedinte", "2025-03-01", "--inst", "TribunalulBUCURESTI",
               get=[Resp(text=(FIX / "wsdl.xml").read_text())], post=[Resp(text=xml)]) == 4
    assert "CautareSedinte.0.dosare" in envelope(capsys)["error"]["message"]


@pytest.mark.parametrize("mutation", ["remove", "wrong-type", "nil"])
def test_required_field_mutations(cli, mutation):
    from justro_shape import NIL, NS, TYPES

    ns = f"{{{NS}}}"
    for op, filename in (("CautareDosare", "dosar.xml"), ("CautareDosare2", "dosar.xml"), ("CautareSedinte", "sedinte.xml")):
        xml = cli.mod.clean((FIX / filename).read_text())
        xml = xml.replace("CautareDosare", op) if op == "CautareDosare2" else xml
        cli.mod.parse_response(op, xml)
        for name, schema in TYPES.items():
            for field in schema["required"]:
                root = ET.fromstring(xml)
                row = root.find(f".//{ns}{name}")
                if row is None:
                    continue
                node = row.find(f"{ns}{field}")
                assert node is not None
                if mutation == "remove":
                    row.remove(node)
                elif mutation == "nil":
                    node.set(NIL, "true")
                else:
                    ET.SubElement(node, f"{ns}Unexpected")
                with pytest.raises(cli.mod.Failure) as exc:
                    cli.mod.parse_response(op, ET.tostring(root, encoding="unicode"))
                assert (exc.value.kind, exc.value.code) == ("drift", 4)
                assert exc.value.field.split(".")[-1] == field


def test_case_response_may_omit_empty_result(cli, capsys):
    xml = (FIX / "empty.xml").read_text().replace("<CautareDosareResult />", "")
    assert cli("--json", "dosar", "--nr", "900001/999/2099", post=[Resp(text=xml)]) == 0
    assert envelope(capsys)["outcome"] == "not_found"


def test_state_dir_follows_xdg_data_home(tmp_path):
    env = {k: v for k, v in os.environ.items() if k != "JUSTRO_HOME"} | {"XDG_DATA_HOME": str(tmp_path)}
    out = subprocess.run([sys.executable, str(ROOT / "justro.py"), "--json", "doctor"], capture_output=True, text=True, env=env).stdout
    assert json.loads(out)["data"]["home"] == str(tmp_path / "justro-cli")


# Chaos matrix: corrupt cooldown, unrecognised 200 pages.
@pytest.mark.parametrize("garbage", ["", "{not json", '"x"', "[]", '{"until": "soon"}'])
def test_corrupt_cooldown_file_fails_closed_never_ok(cli, capsys, garbage):
    (cli.home / "cooldown.json").write_text(garbage)
    code = cli("--json", "dosar", "--nr", "900001/999/2099", post=[Resp(text=(FIX / "dosar.xml").read_text())])
    env = envelope(capsys)
    assert code != 0 and env["ok"] is False and env["error"]["code"] and cli.calls == []


@pytest.mark.parametrize("text", ["", "<html><body>Login</body></html>",
                                  "<?xml version='1.0'?><soap:Envelope xmlns:soap='http://schemas.xmlsoap.org/soap/envelope/'/>"])
def test_200_that_is_not_a_soap_answer_is_exit_4_not_ok(cli, capsys, text):
    assert cli("--json", "dosar", "--nr", "999999/999/2099", post=[Resp(200, text)]) == 4
    env = envelope(capsys)
    assert env["ok"] is False and env["error"]["code"]


def test_robots_5xx_is_unverified_not_ok(cli, capsys):
    (cli.home / "robots.txt").unlink()
    assert cli("--json", "nomenclator", get=[Resp(503)]) != 0
    assert envelope(capsys)["ok"] is False and not any(c[0] == "post" for c in cli.calls)


# Incident test (03/12): the portal answers HTTP only (its HTTPS WSDL returns 525), so every request stays on the documented HTTP URL.
def test_portal_requests_stay_on_the_documented_http_url(cli, capsys):
    (cli.home / "robots.txt").unlink()
    cli("--json", "dosar", "--parte", "Example Energy", "--inst", "TribunalulBUCURESTI",
        get=[Resp(text=""), Resp(text=(FIX / "wsdl.xml").read_text())], post=[Resp(text=(FIX / "empty.xml").read_text())])
    capsys.readouterr()
    assert cli.calls and all(url.startswith("http://portalquery.just.ro/") for _, url in cli.calls), cli.calls


def test_challenged_needs_a_challenge_marker_not_a_widget_word(cli):
    page = "<html><form><div class='g-recaptcha'></div><script src='/cdn-cgi/challenge-platform/scripts/jsd/main.js'></script></form></html>"
    assert not cli.mod.challenged(Resp(200, page))  # a normal page with a contact form and Cloudflare's JS script
    assert cli.mod.challenged(Resp(403, page))  # the same markers with an error status
    assert cli.mod.challenged(Resp(200, "<title>Just a moment...</title>"))
    assert cli.mod.challenged(Resp(200, "", {"cf-mitigated": "challenge"}))


def test_aliases_hints_and_fields(cli, capsys):
    dosar = [Resp(text=(FIX / "dosar.xml").read_text())]
    assert cli("--json", "dosar", "--numar", "900001/999/2099", "--fields", "numar,stadiu", post=dosar) == 0
    d = envelope(capsys)["data"]["dosare"][0]
    assert set(d) == {"numar", "stadiu"}
    assert cli("--json", "dosar", "--number", "900001/999/2099", "--amount", "1", post=[Resp(text=(FIX / "dosar.xml").read_text())]) == 0
    assert envelope(capsys)["data"]["count"] == 1
    for argv, word, fix in ((("--json", "dosr", "--nr", "1/2/2020"), "dosr", "Did you mean `justro --json dosar --nr 1/2/2020`?"),
                            (("--json", "dosar", "--prte", "X"), "--prte", "Did you mean `justro --json dosar --parte X`?"),
                            (("--json", "dosar", "--zzz"), "--zzz", "Run `justro dosar --help`.")):
        assert cli(*argv) == 2
        e = envelope(capsys)["error"]
        assert word in e["message"] and e["next_step"] == fix
    assert cli("--json", "dosar", "--nr", "900001/999/2099", "--fields", "numr", post=[Resp(text=(FIX / "dosar.xml").read_text())]) == 2
    assert "Did you mean 'numar'?" in envelope(capsys)["error"]["next_step"]


# ---- legislatie.just.ro (lege-*) -------------------------------------------------------------------------------

LEGE = FIX / "lege"


def lege_text(name):
    return (LEGE / name).read_text()


def lege_run(cli, *argv, get=(), post=()):
    (cli.home / "robots-legislatie.txt").write_text("")  # fresh allow-all robots: no robots request
    return cli(*argv, get=[Resp(text=t) if isinstance(t, str) else t for t in get], post=[Resp(text=t) if isinstance(t, str) else t for t in post])


def test_lege_nomenclator_and_name_resolution(cli, capsys):
    assert lege_run(cli, "--json", "lege-nomenclator", "types", get=[lege_text("home.html")]) == 0
    values = envelope(capsys)["data"]["values"]
    assert {"id": "5", "name": "ORDIN"} in values and len(values) == 3
    # a name resolves to its id from the cached catalogue (no second request), '?' in the site's names stands for a lost diacritic
    assert lege_run(cli, "--json", "lege-search", "--type", "ordin", "--issuer", "Agenția Națională Exemplu", "--title", "x",
                    get=[lege_text("results_p2.html")]) == 0
    url = cli.calls[-1][1]
    assert "tipdoc=5" in url and "sectiuneact=40" in url and "titlu=x" in url
    assert [c[1] for c in cli.calls].count("https://legislatie.just.ro/") == 1


def test_lege_ambiguous_or_unknown_name_is_usage_with_ids(cli, capsys):
    assert lege_run(cli, "--json", "lege-search", "--issuer", "Agentia Nationala", get=[lege_text("home.html")]) == 2
    err = envelope(capsys)["error"]
    assert err["code"] == "usage" and "40=" in err["next_step"] and "41=" in err["next_step"]
    assert lege_run(cli, "--json", "lege-search", "--type", "nonesuch") == 2  # catalogue cached: nothing more is sent
    assert "lege-nomenclator types" in envelope(capsys)["error"]["next_step"]


def test_lege_search_builds_the_site_query_and_pages(cli, capsys):
    pages = [lege_text("home.html"), lege_text("results_p1.html"), lege_text("results_p2.html")]
    assert lege_run(cli, "--json", "lege-search", "--type", "5", "--number", "7/2025", "--text", "taxa", "--and", "impozit", "--or", "tva",
                    "--issued-from", "2025-02-01", "--in-force-on", "2025-03-01", "--published-in", "Monitorul Oficial", "--published-number", "100",
                    "--limit", "20", get=pages) == 0
    env = envelope(capsys)
    first, second = cli.calls[-2][1], cli.calls[-1][1]
    assert "numardoc=7-2025" in first and "text1=taxa" in first and "op2=%C5%9Fi" in first and "text2=impozit" in first and "op3=sau" in first
    assert "semnatinceputtext=2025%2F02%2F01" in first and "datainvigoaretext=2025%2F03%2F01" in first and "publicatnume=1" in first and "publicatnumar=100" in first
    assert "rezultatePerPagina" not in first and "page=2" in second  # the site's own 10 per page, then the next page link
    data = env["data"]
    assert (data["total"], data["count"], data["truncated"], env["outcome"]) == (3, 3, False, "ok")
    first_act = data["acte"][0]
    assert (first_act["id"], first_act["type"], first_act["number"], first_act["date"], first_act["issuer"]) == ("900001", "LEGE", "12", "2025-02-05", "PARLAMENTUL")
    assert data["acte"][1]["type"] == "ORDIN (A)" and data["acte"][2]["number"] is None


def test_lege_search_limit_truncates_and_fields(cli, capsys):
    assert lege_run(cli, "--json", "lege-search", "--title", "exemplu", "--limit", "1", "--fields", "id,label", get=[lege_text("results_p1.html")]) == 0
    env = envelope(capsys)
    assert env["outcome"] == "truncated" and env["data"]["acte"] == [{"id": "900001", "label": "LEGE 12 05/02/2025"}] and len(cli.calls) == 1
    assert "rezultatePerPagina" not in cli.calls[0][1]  # 10 per request is the site default


def test_lege_search_with_a_total_and_no_readable_row_is_drift_not_empty(cli, capsys):
    changed = lege_text("results_p1.html").replace("search_result_item", "result-card")
    assert lege_run(cli, "--json", "lege-search", "--title", "exemplu", get=[changed]) == 4
    env = envelope(capsys)
    assert (env["outcome"], env["error"]["code"]) == ("drift", "drift") and "3 acts" in env["error"]["message"]
    past = lege_text("results_empty.html").replace("0 document(e)", "3 document(e)")
    assert lege_run(cli, "--json", "lege-search", "--title", "exemplu", "--cursor", "9", get=[past]) == 2
    assert "past the last" in envelope(capsys)["error"]["message"]


def test_lege_search_empty_and_usage(cli, capsys):
    assert lege_run(cli, "--json", "lege-search", "--title", "nothing", get=[lege_text("results_empty.html")]) == 0
    assert envelope(capsys)["outcome"] == "empty"
    for argv in (("lege-search",), ("lege-search", "--title", "a", "--in-force-on", "01/03/2025"), ("lege-search", "--number", "abc"),
                 ("lege-search", "--title", "a", "--and", "1", "--and", "2", "--or", "3", "--or", "4")):
        cli.calls.clear()
        assert lege_run(cli, "--json", *argv) == 2 and cli.calls == [], argv
        assert envelope(capsys)["error"]["code"] == "usage"


def test_lege_get_reads_versions_and_text(cli, capsys):
    assert lege_run(cli, "--json", "lege-get", "900001", "--text", get=[lege_text("act.html")]) == 0
    data = envelope(capsys)["data"]
    assert (data["id_act"], data["form"], data["issuer"], data["title"]) == ("900050", "consolidated", "PARLAMENTUL", "EXEMPLU DE LEGE din 5 februarie 2025")
    assert data["versions"] == [{"date": "2025-06-01", "id": "900050", "current": True}, {"date": "2025-01-01", "id": "900040", "current": False},
                                {"date": "2024-01-01", "id": "900030", "current": False}]
    assert "Art. 1 Prima regula & a doua." in data["text"].splitlines() and data["text_chars"] == len(data["text"])
    assert data["points_to"] == [{"id": "900001", "name": "LEGEA nr. 12/2025"}, {"id": "900002", "name": "ordinul"}]  # a short body: where the text may live
    assert cli.calls[-1][1].endswith("/Public/DetaliiDocument/900001")


def test_lege_get_follows_a_pointer_only_body_to_the_act_with_the_text(cli, capsys):
    assert lege_run(cli, "--json", "lege-get", "900060", "--text", get=[lege_text("act_pointer.html"), lege_text("act.html")]) == 0
    data = envelope(capsys)["data"]
    assert data["followed_from"] == "900060" and data["id"] == "900001" and "text_in" not in data
    assert "Art. 1 Prima regula & a doua." in data["text"].splitlines()
    assert [c[1].rsplit("/", 1)[1] for c in cli.calls] == ["900060", "900001"]


def test_lege_get_at_date_opens_the_older_version(cli, capsys, tmp_path):
    out = tmp_path / "act.txt"
    assert lege_run(cli, "--json", "lege-get", "900001", "--at", "2025-03-01", "--text", "--out", str(out), get=[lege_text("act.html"), lege_text("act_old.html")]) == 0
    data = envelope(capsys)["data"]
    assert data["at"] == {"requested": "2025-03-01", "version": "2025-01-01"} and data["id_act"] == "900040"
    assert "veche" in data["text"] and "veche" in out.read_text() and cli.calls[-1][1].endswith("/DetaliiDocument/900040")
    assert lege_run(cli, "--json", "lege-get", "900001", "--at", "2020-01-01") == 4  # cached act: no oldest version that early
    assert envelope(capsys)["error"]["code"] == "not_found"
    assert lege_run(cli, "--json", "lege-get", "900001", "--out", str(out)) == 2  # never overwrites
    assert lege_run(cli, "--json", "lege-get", "../x") == 2


def test_out_takes_a_relative_path(cli, capsys, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert lege_run(cli, "--json", "lege-get", "900001", "--at", "2025-03-01", "--out", "act.txt", get=[lege_text("act.html"), lege_text("act_old.html")]) == 0
    assert "veche" in (tmp_path / "act.txt").read_text()


def test_lege_get_base_form_url_and_text_cut(cli, capsys):
    assert lege_run(cli, "--json", "lege-get", "900001", "--base", "--text", "--max-chars", "10", get=[lege_text("act.html")]) == 0
    env = envelope(capsys)
    assert env["outcome"] == "truncated" and len(env["data"]["text"]) == 10 and env["data"]["form"] == "base"
    assert cli.calls[-1][1].endswith("/DetaliiDocument/900001?isFormaDeBaza=True&rep=True")


def test_a_cut_act_text_says_so_and_how_to_get_the_rest(cli, capsys):
    argv = ("lege-get", "900001", "--text", "--max-chars", "10")
    assert lege_run(cli, "--json", *argv, get=[lege_text("act.html")]) == 0
    got = capsys.readouterr()
    data = json.loads(got.out)["data"]
    assert data["truncated"] is True and data["text_truncated"] is True
    assert data["note"].startswith(f"TRUNCATED: the text is cut at 10 of {data['text_chars']} characters") and "--max-chars 0" in data["note"] and "--out" in data["note"]
    assert data["note"] in got.err  # `--json | jq .data.text | grep` shows it too
    assert lege_run(cli, *argv) == 0
    got = capsys.readouterr()
    assert got.out.splitlines()[-1] == data["note"] and data["note"] in got.err  # on both: a grep or a 2>/dev/null hides one of them
    assert lege_run(cli, "lege-get", "900001", "--text", "--max-chars", "0") == 0
    got = capsys.readouterr()
    assert "TRUNCATED" not in got.out + got.err


def test_a_cut_list_says_so_in_text_mode(cli, capsys):
    assert lege_run(cli, "lege-search", "--title", "exemplu", "--limit", "1", get=[lege_text("results_p1.html")]) == 0
    got = capsys.readouterr()
    assert got.out.splitlines()[-1] == "TRUNCATED: only 1 rows shown; raise --limit or pass --all" and "TRUNCATED" in got.err
    assert lege_run(cli, "--json", "lege-search", "--title", "exemplu", "--limit", "1") == 0  # cached page
    data = envelope(capsys)["data"]
    assert data["truncated"] is True and data["next_cursor"] is None  # the page's own number would return the same row for ever
    assert lege_run(cli, "lege-search", "--title", "exemplu", "--limit", "2") == 0  # a whole page: the next one is a cursor away
    assert capsys.readouterr().out.splitlines()[-1] == "TRUNCATED: only 2 rows shown; raise --limit, or continue with --cursor 2"
    xml = (FIX / "dosar.xml").read_text()
    one = re.findall(r"<Dosar>.*?</Dosar>", xml, re.S)[0]
    assert cli("dosar", "--parte", "x", "--limit", "1", post=[Resp(text=xml.replace(one, one * 2))]) == 0
    assert "TRUNCATED: only 1 rows shown; raise --limit or pass --all (1000 or more dosare: --split)" in capsys.readouterr().out


def test_lege_links_parses_rows_and_filters_section(cli, capsys):
    assert lege_run(cli, "--json", "lege-links", "900001", "--kind", "suferite", "--kind", "refera", post=[lege_text("fisa.json"), lege_text("fisa_none.json")]) == 0
    data = envelope(capsys)["data"]
    assert data["counts"] == {"suferite": 2, "refera": 0}
    assert data["suferite"][0] == {"section": "Actul", "relation": "MODIFICAT DE", "id": "900002", "label": "ORDIN 7 06/02/2025", "type": "ORDIN", "number": "7", "date": "2025-02-06"}
    assert [c[1] for c in cli.calls] == ["https://legislatie.just.ro/Public/actiuniSuferite", "https://legislatie.just.ro/Public/referaPe"]
    assert lege_run(cli, "--json", "lege-links", "900001", "--kind", "suferite", "--section", "art. 2") == 0  # same POST: cached
    assert [r["id"] for r in envelope(capsys)["data"]["suferite"]] == ["900003"]
    assert lege_run(cli, "--json", "lege-links", "900009", "--kind", "induse", post=[lege_text("fisa_none.json")]) == 0
    assert envelope(capsys)["outcome"] == "empty"


def test_lege_latest(cli, capsys):
    assert lege_run(cli, "--json", "lege-latest", get=[lege_text("home.html")]) == 0
    data = envelope(capsys)["data"]
    assert [a["id"] for a in data["latest"]] == ["900001", "900002"] and data["latest"][1]["type"] == "ORDIN (A)"
    assert data["codes"] == [{"id": "900100", "name": "Noul cod exemplu", "url": "https://legislatie.just.ro/Public/DetaliiDocument/900100"},
                             {"id": None, "name": "Pdf", "url": "https://example.invalid/x.pdf"}]  # a file on another site has no act id


def test_lege_not_found_page_and_redirect(cli, capsys):
    missing = Resp(500, "<html><h2>Pagina nu a fost gasita</h2></html>")
    assert lege_run(cli, "--json", "lege-get", "900099", get=[missing]) == 4
    assert envelope(capsys)["error"]["code"] == "not_found"
    assert lege_run(cli, "--json", "lege-get", "900098", get=[Resp(302, "")]) == 4
    assert envelope(capsys)["outcome"] == "not_found"


def test_lege_drift_names_the_missing_part(cli, capsys):
    assert lege_run(cli, "--json", "lege-get", "900001", get=["<html><title>x - Portal Legislativ</title></html>"]) == 4
    err = envelope(capsys)["error"]
    assert err["code"] == "drift" and "act text block" in err["message"]


@pytest.mark.parametrize("status,headers", [(403, {}), (429, {"Retry-After": "120"}), (200, {"cf-mitigated": "challenge"})])
def test_lege_block_writes_its_own_cooldown(cli, capsys, status, headers):
    assert lege_run(cli, "--json", "lege-latest", get=[Resp(status, "x", headers)]) == 5
    assert envelope(capsys)["outcome"] == "blocked"
    assert (cli.home / "cooldown-legislatie.json").exists() and not (cli.home / "cooldown.json").exists()
    cli.calls.clear()
    assert lege_run(cli, "--json", "lege-latest") == 5 and cli.calls == []  # durable
    envelope(capsys)
    assert cli("doctor", "--json") == 0
    assert envelope(capsys)["data"]["legislatie"]["cooldown"]["active"]
    assert lege_run(cli, "--json", "dosar", "--nr", "900001/999/2099", post=[Resp(text=(FIX / "empty.xml").read_text())]) == 0  # the SOAP host is not stopped
    envelope(capsys)


def test_lege_missing_robots_redirect_is_absent_not_a_block(cli, capsys):
    assert cli("--json", "lege-latest", get=[Resp(302, ""), Resp(text=lege_text("home.html"))]) == 0
    assert [c[1] for c in cli.calls] == ["https://legislatie.just.ro/robots.txt", "https://legislatie.just.ro/"]
    assert (cli.home / "robots-legislatie.txt").read_text() == ""
    envelope(capsys)


# ---- rule 16: request budget and cursors -------------------------------------------------------------------------

def test_lege_search_stops_at_20_requests_and_resumes_at_the_cursor(cli, capsys):
    page = lege_text("results_p1.html")  # an endless site: every page says there is a next one
    assert lege_run(cli, "--json", "lege-search", "--title", "x", "--limit", "1000", get=[page] * 30) == 0
    env = envelope(capsys)
    pages = [c[1] for c in cli.calls if "RezultateCautare" in c[1]]
    assert len(cli.calls) == 20 and "rezultatePerPagina" not in pages[0] and "page=20" in pages[-1]
    assert (env["outcome"], env["data"]["next_cursor"], env["data"]["requests"]) == ("truncated", "21", 20)
    cli.calls.clear()
    assert lege_run(cli, "--json", "lege-search", "--title", "x", "--limit", "1000", "--cursor", "21", get=[page] * 30) == 0
    assert "page=21" in cli.calls[0][1] and envelope(capsys)["data"]["next_cursor"] == "41"


def test_lege_search_all_stops_at_200_requests(cli, capsys):
    assert lege_run(cli, "--json", "lege-search", "--title", "x", "--all", get=[lege_text("results_p1.html")] * 250) == 0
    assert len(cli.calls) == 200 and envelope(capsys)["data"]["next_cursor"] == "201"


def test_lege_search_dry_run_sends_nothing(cli, capsys):
    assert lege_run(cli, "--json", "lege-search", "--title", "x", "--limit", "30", "--dry-run") == 0
    env = envelope(capsys)
    assert cli.calls == [] and env["outcome"] == "preview" and (env["data"]["estimated_requests"], env["data"]["max_requests"]) == (3, 20)


def capped_window(cli, monkeypatch):
    """A SOAP service whose every window of more than one day answers the 1000-row cap."""
    row = re.findall(r"<Dosar>.*</Dosar>", (FIX / "dosar.xml").read_text(), re.S)[0]
    head, tail = (FIX / "dosar.xml").read_text().split(row)

    def post(url, data=b"", **kw):
        cli.calls.append(("post", url))
        start, stop = (re.findall(rf"<{t}>(\d{{4}}-\d\d-\d\d)", data.decode())[0] for t in ("dataStart", "dataStop"))
        return Resp(text=head + row * (1000 if start < stop else 1) + tail)
    monkeypatch.setattr(cli.mod.requests, "post", post)


def test_dosar_split_stops_at_20_requests_with_a_window_cursor(cli, capsys, monkeypatch):
    capped_window(cli, monkeypatch)
    assert cli("--json", "dosar", "--from", "2026-01-01", "--to", "2026-12-31", "--split") == 0
    env = envelope(capsys)
    assert len(cli.calls) == 20 and env["outcome"] == "truncated" and env["data"]["requests"] == 20
    cursor = env["data"]["next_cursor"]
    assert "2026-01-01" < cursor <= "2026-12-31"
    cli.calls.clear()
    assert cli("--json", "dosar", "--from", "2026-01-01", "--to", "2026-12-31", "--split", "--cursor", cursor) == 0
    assert len(cli.calls) == 20 and envelope(capsys)["data"]["next_cursor"] > cursor  # the next 20, further on


def test_dosar_cursor_needs_split_and_a_date_inside_the_window(cli, capsys):
    for argv in (("--nr", "1/2/2026", "--cursor", "2026-02-01"), ("--from", "2026-01-01", "--to", "2026-03-01", "--split", "--cursor", "2025-12-01"),
                 ("--from", "2026-01-01", "--to", "2026-03-01", "--split", "--cursor", "2026-03-02")):
        assert cli("--json", "dosar", *argv) == 2 and cli.calls == [], argv
        assert envelope(capsys)["error"]["code"] == "usage"


def test_dosar_dry_run_counts_without_sending(cli, capsys):
    assert cli("--json", "dosar", "--nr", "1/2/2026", "--dry-run") == 0
    assert cli.calls == [] and envelope(capsys)["data"]["estimated_requests"] == 1
    assert cli("--json", "dosar", "--from", "2026-01-01", "--to", "2026-03-01", "--split", "--dry-run") == 0
    assert cli.calls == [] and envelope(capsys)["data"]["max_requests"] == 20


# ---- cut bodies and windows left unread ---------------------------------------------------------------------------

class Cut(Resp):
    """A body cut half-way: requests raises while reading it, so without stream=True the status is never seen."""
    def iter_content(self, size):
        yield self.content
        raise requests.exceptions.ChunkedEncodingError("cut")


CUT_REFUSALS = [Cut(403, "no"), Cut(429, "no"), Cut(200, "", {"cf-mitigated": "challenge"}), Cut(503, "<title>Just a moment")]


@pytest.mark.parametrize("reply", CUT_REFUSALS)
def test_a_refusal_cut_half_way_is_sent_once_and_cools_down(cli, capsys, reply):
    assert cli("--json", "dosar", "--nr", "1/2/2026", post=[reply] * 4) == 5
    assert envelope(capsys)["outcome"] == "blocked" and len(cli.calls) == 1 and (cli.home / "cooldown.json").exists()
    assert lege_run(cli, "--json", "lege-latest", get=[reply] * 3) == 5
    assert envelope(capsys)["outcome"] == "blocked" and len(cli.calls) == 2 and (cli.home / "cooldown-legislatie.json").exists()


@pytest.mark.parametrize("argv,name", [(("dosar", "--nr", "1/2/2026"), ""), (("lege-latest",), "-legislatie")])
def test_a_robots_refusal_cut_half_way_cools_down(cli, capsys, argv, name):
    for f in cli.home.glob("robots*.txt"):
        f.unlink()
    assert cli("--json", *argv, get=[CUT_REFUSALS[0]]) == 5
    assert envelope(capsys)["outcome"] == "blocked" and (cli.home / f"cooldown{name}.json").exists()


def test_an_ordinary_cut_body_is_still_retried_then_exit_4(cli, capsys):
    assert cli("--json", "dosar", "--nr", "1/2/2026", post=[Cut(200, "<soap")] * 4) == 4
    error = envelope(capsys)["error"]
    assert (error["code"], error["retryable"]) == ("network", True) and len(cli.calls) == 4


def test_dosar_split_reads_every_day_when_the_budget_ends_on_a_one_day_window(cli, capsys, monkeypatch):
    capped_window(cli, monkeypatch)
    post, days = cli.mod.requests.post, set()

    def record(url, data=b"", **kw):
        start, stop = (re.findall(rf"<{t}>(\d{{4}}-\d\d-\d\d)", data.decode())[0] for t in ("dataStart", "dataStop"))
        if start == stop:
            days.add(start)
        return post(url, data=data, **kw)
    monkeypatch.setattr(cli.mod.requests, "post", record)
    monkeypatch.setattr(cli.mod, "CAP", 4)
    window = ("--json", "dosar", "--from", "2026-01-01", "--to", "2026-01-08", "--split")
    assert cli(*window) == 0
    cursor = envelope(capsys)["data"]["next_cursor"]
    assert cursor == "2026-01-02" and days == {"2026-01-01"}
    for _ in range(9):
        if cursor is None:
            break
        assert cli(*window, "--cursor", cursor) == 0
        cursor = envelope(capsys)["data"]["next_cursor"]
    assert cursor is None and days == {f"2026-01-0{n}" for n in range(1, 9)}


def test_dosar_split_cursor_moves_the_first_date_pair_even_inside_the_second(cli, capsys, monkeypatch):
    def post(url, data=b"", **kw):
        cli.calls.append(("post", url))
        xml = (FIX / "dosar.xml").read_text()
        row = re.findall(r"<Dosar>.*</Dosar>", xml, re.S)[0]
        return Resp(text=xml.replace("CautareDosare", "CautareDosare2").replace(row, row * 1000))
    monkeypatch.setattr(cli.mod.requests, "post", post)
    monkeypatch.setattr(cli.mod, "CAP", 2)  # the whole window, 5 January, then the budget ends halving its modification dates
    assert cli("--json", "dosar", "--from", "2026-01-05", "--to", "2026-01-06", "--modified-from", "2026-03-01", "--modified-to", "2026-03-08", "--split") == 1
    assert "--cursor 2026-01-05" in envelope(capsys)["error"]["next_step"]


def test_dosar_split_limit_that_cuts_rows_already_read_gives_no_cursor(cli, capsys, monkeypatch):
    xml = (FIX / "dosar.xml").read_text()
    row = re.findall(r"<Dosar>.*</Dosar>", xml, re.S)[0]

    def post(url, data=b"", **kw):
        start, stop = (re.findall(rf"<{t}>(\d{{4}}-\d\d-\d\d)", data.decode())[0] for t in ("dataStart", "dataStop"))
        rows = "".join(row.replace("900001/999/2099", f"{i}{start[-2:]}/999/2099") for i in range(1000 if start < stop else 600))
        return Resp(text=xml.replace(row, rows))
    monkeypatch.setattr(cli.mod.requests, "post", post)
    monkeypatch.setattr(cli.mod, "CAP", 7)  # three windows, days 1 and 2, the 3-4 window, day 3: 1800 rows read, day 4 not
    assert cli("--json", "dosar", "--from", "2026-01-01", "--to", "2026-01-08", "--split", "--limit", "1500", "--fields", "numar") == 0
    data = envelope(capsys)["data"]
    assert (data["count"], data["truncated"], data["next_cursor"]) == (1500, True, None)


def test_lege_search_without_a_next_link_but_more_in_the_total_is_drift(cli, capsys):
    page = lege_text("results_p2.html").replace("3 document(e)", "30 document(e)")
    assert lege_run(cli, "--json", "lege-search", "--title", "exemplu", get=[page]) == 4
    error = envelope(capsys)["error"]
    assert error["code"] == "drift" and "30 acts" in error["message"]


def test_catalogues_and_links_carry_the_list_keys(cli, capsys):
    for argv, reply in ((("lege-nomenclator",), {"get": [lege_text("home.html")]}), (("lege-links", "900001", "--kind", "suferite"), {"post": [lege_text("fisa.json")]}),
                        (("nomenclator",), {"get": [(FIX / "wsdl.xml").read_text()]})):
        assert lege_run(cli, "--json", *argv, **reply) == 0
        data = envelope(capsys)["data"]
        assert (data["truncated"], data["next_cursor"]) == (False, None), argv


def test_fields_without_json_prints_one_line_per_row(cli, capsys):
    assert cli("dosar", "--nr", "900001/999/2099", "--fields", "numar,sedinte,institutie", post=[Resp(text=(FIX / "dosar.xml").read_text())]) == 0
    line, = capsys.readouterr().out.splitlines()
    assert line.startswith("900001/999/2099 | [{") and line.endswith("| TribunalulBUCURESTI")
    assert cli("sedinte", "2025-03-01", "--inst", "TribunalulBUCURESTI", "--fields=data", post=[Resp(text=(FIX / "sedinte.xml").read_text())],
               get=[Resp(text=(FIX / "wsdl.xml").read_text())]) == 0
    assert capsys.readouterr().out.startswith("2025-03-01")
    assert lege_run(cli, "lege-search", "--title", "x", "--limit", "1", "--fields", "id", get=[lege_text("results_p1.html")]) == 0
    rows = capsys.readouterr().out.splitlines()
    assert rows[0].isdigit() and rows[1].startswith("TRUNCATED: only 1 rows shown")


def test_lege_get_refuses_base_with_at(cli, capsys):
    assert lege_run(cli, "--json", "lege-get", "900001", "--base", "--at", "2025-07-01", get=[lege_text("act.html")]) == 2
    assert "--base" in envelope(capsys)["error"]["message"] and cli.calls == []


def test_a_full_issuer_name_wins_over_the_longer_names_that_contain_it(cli, capsys):
    home = re.sub(r'(<select[^>]*id="EmitentAct"[^>]*>).*?</select>', r'\1<option value="1">Agen?ia X</option><option value="2">Agen?ia X Doi</option></select>', lege_text("home.html"), flags=re.S)
    assert lege_run(cli, "--json", "lege-search", "--issuer", "Agenția X", get=[home, lege_text("results_empty.html")]) == 0
    assert "sectiuneact=1" in cli.calls[-1][1]


def test_every_request_is_in_the_count_of_the_site(cli, tmp_path):
    assert cli("--json", "dosar", "--nr", "900001/999/2099", post=[Resp(text=(FIX / "dosar.xml").read_text())]) == 0
    assert len(cli.calls) == len(json.loads((tmp_path / "counts/justro.json").read_text())) == 1


def test_a_full_request_count_is_busy_and_nothing_is_sent(cli, capsys):
    from cli_session import pacing

    pacing.CAPS.write_text('{"justro": {"hour": 1}}')
    pacing.Count("justro").take()  # the hour is full
    assert cli("--json", "dosar", "--nr", "900001/999/2099") == 5 and cli.calls == []
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "busy"
