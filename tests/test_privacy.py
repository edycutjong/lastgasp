"""Nothing from this machine or account may leave in an envelope, or sit in the committed evidence."""

import getpass
import json
import socket
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from conftest import API_KEY

from lastgasp import config
from lastgasp.recorder import Recorder, read_items, scan
from lastgasp.run import one_run, summary
from lastgasp.tracing import hide_home

HOST = socket.gethostname()
PRIVATE = [HOST, HOST.split(".")[0], str(Path.home()), API_KEY, "user_abc"]
COMMITTED = config.ROOT / "evidence"


def real_secrets():
    """The keys configured on this machine, if any. Read before the fixtures replace them."""
    for model in config.MODELS.values():
        try:
            yield config.api_key(model)
        except SystemExit:
            pass
    if dsn := config.sentry_dsn():
        yield urlsplit(dsn).username


def envelopes(run_id):
    return (config.EVIDENCE / "runs" / "test" / run_id / "envelopes.jsonl").read_text()


def test_scan_finds_what_it_should():
    assert scan(f"x {HOST} y", [HOST]) and scan("/Users/someone/x", []) and scan("a@b.co", [])


@pytest.mark.parametrize("arm", ["A", "B", "C"])
def test_captured_run_is_clean(scripted, options, arm):
    with Recorder() as recorder:
        one_run(recorder, "r1", options(arm=arm))
    text = envelopes("r1")
    assert "lastgasp-worker" in text and "execute_tool issue_refund" in text
    assert scan(text, PRIVATE) == []


def test_captured_error_is_clean(scripted, options):
    scripted.fail_at = 1
    with Recorder() as recorder:
        one_run(recorder, "r1", options())
    text = envelopes("r1")
    assert r"\"type\":\"event\"" in text and "RateLimitError" in text and "HTTP 429" in text
    assert scan(text, PRIVATE) == []


def test_forwarding_swaps_only_the_key(scripted, options, tmp_path):
    real_key = "public-dsn-key"
    with Recorder() as sentry:
        sentry.output = tmp_path / "sentry.jsonl"
        with Recorder(sentry.dsn.replace("lastgasp@", f"{real_key}@")) as recorder:
            truth = one_run(recorder, "r1", options())
        request = recorder._for_sentry(
            b"{}\n", {"X-Sentry-Auth": "Sentry sentry_key=lastgasp, sentry_version=7"}
        )
    assert request.get_header("X-sentry-auth") == f"Sentry sentry_key={real_key}, sentry_version=7"
    assert truth["forwarded"] and all(f["status"] == 200 for f in truth["forwarded"])

    saved = [json.loads(line)["envelope"] for line in envelopes("r1").splitlines()]
    sent = [json.loads(line)["envelope"] for line in sentry.output.read_text().splitlines()]
    assert not any(real_key in e for e in saved) and all(real_key in e.partition("\n")[0] for e in sent)
    assert [e.partition("\n")[2] for e in saved] == [e.partition("\n")[2] for e in sent]


def test_a_refused_forward_is_recorded(scripted, options):
    with Recorder("http://key@127.0.0.1:9/1") as recorder:  # nothing listens on port 9
        truth = one_run(recorder, "r1", options())
    assert truth["forwarded"] and all(f["status"] == "URLError" for f in truth["forwarded"])
    assert "NOT ACCEPTED BY SENTRY" in summary(truth)


def test_bare_home_path_is_hidden():
    assert hide_home({"a": [str(Path.home()), f"file -b {Path.home()}/x/python3"]}) == {
        "a": ["~/", "file -b ~/python3"]
    }


def test_committed_evidence_is_clean():
    secrets = [*PRIVATE, getpass.getuser(), *real_secrets()]
    own_runs = COMMITTED / "runs" / "scratch"  # git ignores it: a reader's runs, made on their machine
    for path in (p for p in COMMITTED.rglob("*") if p.is_file() and not p.is_relative_to(own_runs)):
        assert scan(path.read_text(), secrets) == [], path


def test_envelope_items_parse_with_and_without_a_length():
    text = '{}\n{"type":"a","length":7}\n{"x":1}\n{"type":"b"}\n{"y":2}\n'
    assert [(h["type"], p) for h, p in read_items(text)] == [("a", {"x": 1}), ("b", {"y": 2})]
