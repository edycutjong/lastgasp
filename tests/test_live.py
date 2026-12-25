"""The live view shows what the saved runs say: the same rows, the same losses, the same money."""

import json
import re

import pytest

from lastgasp import compare, config, live, run
from lastgasp.recorder import Recorder

PUBLISHED = config.EVIDENCE / "runs" / "published"


def seen(run_id, attempt=1):
    """The rows of one process of a published run, as the view shows them once the run is over."""
    saved = compare.load(PUBLISHED / run_id)
    log = saved["truth"]["attempts"][attempt - 1]["events"]
    rows = live.steps(log, compare.of_attempt(saved["arrived"], attempt), now=log[-1]["t"] + 60)
    return [(row["text"], row["status"]) for row in rows]


def test_default_delivery_loses_the_refund():
    assert seen("published-A-K2-SIGKILL-1") == [
        ("model call 1", "sent"),
        ("lookup_order", "sent"),
        ("model call 2", "never sent"),
        ("issue_refund $18", "never sent"),
        ("SIGKILL", "killed"),
    ]


def test_the_note_is_sent_and_the_refund_is_not():
    assert seen("published-C-K2-SIGKILL-1")[-3:] == [
        ("note: intent issue_refund", "sent"),
        ("issue_refund $18", "never sent"),
        ("SIGKILL", "killed"),
    ]
    assert seen("published-C-K2-SIGKILL-1", attempt=2)[0] == ("did money move? yes", "sent")


@pytest.mark.parametrize("folder", sorted(PUBLISHED.glob("*-1")), ids=lambda f: f.name)
def test_rows_agree_with_the_trace(folder):
    """As many rows say "sent" as there are steps in what arrived, the outer span left out."""
    saved = compare.load(folder)
    for attempt, its in enumerate(saved["truth"]["attempts"], 1):
        arrived = compare.steps(compare.of_attempt(saved["arrived"], attempt))
        rows = live.steps(its["events"], compare.of_attempt(saved["arrived"], attempt), its["started"] + 900)
        assert sum(r["status"] == "sent" for r in rows) == len(arrived) - arrived.count("invoke_agent")


def test_nothing_is_called_lost_before_the_recorder_had_its_time():
    log = [{"t": 1.0, "kind": "tool", "name": "issue_refund", "arguments": {"amount": 18}}]
    log += [{"t": 1.0, "kind": "kill", "signal": "SIGKILL"}]
    assert [row["status"] for row in live.steps(log, [], now=1.0 + run.SETTLE_S / 2)] == ["waiting", "killed"]
    assert [row["status"] for row in live.steps(log, [], now=1.1 + run.SETTLE_S)] == ["never sent", "killed"]


def test_screen_fits_a_terminal():
    saved = compare.load(PUBLISHED / "published-C-K2-SIGKILL-1")
    logs = [a["events"] for a in saved["truth"]["attempts"]]
    lines = live.screen("C", logs, saved["arrived"], logs[-1][-1]["t"], forwarded=True)
    assert max(len(re.sub(r"\x1b\[[0-9;]*m", "", line)) for line in lines) <= live.WIDTH


def test_live_run_and_ledger_view(scripted, options, capsys, monkeypatch):
    monkeypatch.setattr(config, "sentry_dsn", lambda: None)
    live.follow(options(batch=run.SCRATCH, kill="K2"))
    text = capsys.readouterr().out
    assert "SIGKILL" in text and "never sent" in text and "To the customer" in text
    folder = config.DATA / run.SCRATCH / "scratch-A-K2-SIGKILL-1"
    assert live.payments(folder) == [1800, 1800]
    assert live.draw_ledger([1800, 1800])[-1] == "total $36.00"
    assert json.loads((folder / "events-1.jsonl").read_text().splitlines()[-1])["kind"] == "kill"


def test_ledger_view_reads_the_payments(scripted, options):
    with Recorder() as recorder:
        run.one_run(recorder, "r1", options(kill="K2"))
    assert live.payments(config.DATA / "test" / "r1") == [1800, 1800]
    assert live.payments(config.DATA / "test" / "missing") == []
