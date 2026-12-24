"""Nothing from this machine or account may leave in an envelope, or sit in the committed evidence."""

import getpass
import socket
from pathlib import Path

import pytest
from conftest import API_KEY

from lastgasp import config
from lastgasp.recorder import Recorder, read_items, scan
from lastgasp.run import one_run

HOST = socket.gethostname()
PRIVATE = [HOST, HOST.split(".")[0], str(Path.home()), API_KEY, "user_abc"]
COMMITTED = config.ROOT / "evidence"


def envelopes(run_id):
    return (config.EVIDENCE / "runs" / "test" / run_id / "envelopes.jsonl").read_text()


def test_scan_finds_what_it_should():
    assert scan(f"x {HOST} y", [HOST]) and scan("/Users/someone/x", []) and scan("a@b.co", [])


@pytest.mark.parametrize("arm", ["A", "B"])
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


def test_real_dsn_key_is_not_saved_and_the_body_is_forwarded_unchanged(scripted, options, tmp_path):
    with Recorder() as sentry:
        sentry.key, sentry.output = "0123456789abcdef0123456789abcdef", tmp_path / "sentry.jsonl"
        with Recorder(sentry.dsn) as recorder:
            one_run(recorder, "r1", options())
        assert recorder.forwarded and all(f["status"] == 200 for f in recorder.forwarded)
    text, sent = envelopes("r1"), sentry.output.read_text()
    assert sentry.key not in text and sentry.key in sent
    assert text.count("\n") == sent.count("\n")
    received = {line.partition('"envelope"')[2].replace(sentry.key, "DSN_KEY") for line in sent.splitlines()}
    assert received == {line.partition('"envelope"')[2] for line in text.splitlines()}


def test_committed_evidence_is_clean():
    secrets = [*PRIVATE, getpass.getuser()]
    for path in (p for p in COMMITTED.rglob("*") if p.is_file()):
        assert scan(path.read_text(), secrets) == [], path


def test_envelope_items_parse_with_and_without_a_length():
    text = '{}\n{"type":"a","length":7}\n{"x":1}\n{"type":"b"}\n{"y":2}\n'
    assert [(h["type"], p) for h, p in read_items(text)] == [("a", {"x": 1}), ("b", {"y": 2})]
