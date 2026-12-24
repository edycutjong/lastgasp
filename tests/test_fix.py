"""Arm C: what is in the trace, in the ledger and on the order after a kill."""

import json

import pytest

from lastgasp import compare, config
from lastgasp.check import check_clean, check_killed
from lastgasp.compare import of_attempt, step, steps
from lastgasp.recorder import Recorder
from lastgasp.run import one_run


def killed(options, point, signal="SIGKILL"):
    with Recorder() as recorder:
        one_run(recorder, "c1", options(arm="C", kill=point, signal=signal))
    run = compare.load(config.EVIDENCE / "runs" / "test" / "c1")
    assert check_killed(run) == []
    return run, compare.row(run)


def one(spans, name):
    (found,) = [s for s in spans if step(s) == name]
    return found


@pytest.mark.parametrize("signal", ["SIGKILL", "SIGTERM"])
@pytest.mark.parametrize("point", ["K1", "K2", "K3", "K4", "K5"])
def test_one_refund_and_one_receipt_wherever_it_dies(scripted, options, point, signal):
    _run, row = killed(options, point, signal)
    assert (row["ledger_rows"], row["receipts"]) == (1, 1)
    assert row["restart_refund_calls"] == 1  # the scripted model always asks again; the key stops it
    if row["money_moved"]:
        assert row["trace_refund"] != "neither"


def test_intent_gets_out_before_the_money_moves(scripted, options):
    run, row = killed(options, "K2")
    assert row["trace_refund"] == "intent only"
    intent = one(of_attempt(run["arrived"], 1), "intent issue_refund")["attributes"]
    assert intent["lastgasp.idempotency_key"] == "T-1:A17"
    assert (intent["lastgasp.intent.order_id"], intent["lastgasp.intent.amount"]) == ("A17", 18)
    assert "gen_ai.operation.name" not in intent
    arrived = next(json.loads(line)["received"] for line in envelopes() if "intent issue_refund" in line)
    assert arrived < run["truth"]["attempts"][0]["after"]["ledger"][0]["at"]


def envelopes():
    return (config.EVIDENCE / "runs" / "test" / "c1" / "envelopes.jsonl").read_text().splitlines()


def test_sigterm_handler_sends_the_interrupted_step_and_the_root(scripted, options):
    run, row = killed(options, "K2", "SIGTERM")
    assert row["trace_refund"] == "interrupted"
    assert steps(of_attempt(run["arrived"], 1))[-1] == "invoke_agent"


def test_restart_asks_the_ledger_and_links_to_the_dead_run(scripted, options):
    run, _ = killed(options, "K2")
    dead, restart = of_attempt(run["arrived"], 1), of_attempt(run["arrived"], 2)
    decide = one(restart, "decide did_money_move")["attributes"]
    assert (decide["lastgasp.money_moved"], decide["lastgasp.order_repaired"]) == (True, True)
    assert not any(k.startswith("gen_ai.operation") for k in decide)
    intent, root = one(dead, "intent issue_refund"), one(restart, "invoke_agent")
    (link,) = root["links"]
    assert (link["trace_id"], link["span_id"]) == (intent["trace_id"], intent["span_id"])
    assert root["trace_id"] != intent["trace_id"]
    assert len({s["attributes"]["gen_ai.conversation.id"] for s in run["arrived"]}) == 1


def test_restart_before_any_refund_says_no_money_moved(scripted, options):
    run, _ = killed(options, "K1")
    decide = one(of_attempt(run["arrived"], 2), "decide did_money_move")["attributes"]
    assert (decide["lastgasp.money_moved"], decide["lastgasp.order_repaired"]) == (False, False)


def test_clean_run_has_two_intents_and_no_extra_tool_spans(scripted, options):
    with Recorder() as recorder:
        one_run(recorder, "c1", options(arm="C"))
    run = compare.load(config.EVIDENCE / "runs" / "test" / "c1")
    assert check_clean(run) == []
    names = steps(run["arrived"])
    assert [n for n in names if n.startswith("intent")] == ["intent issue_refund", "intent send_receipt"]
    assert "decide did_money_move" not in names


def test_probe_intent_without_money(scripted, options):
    _, row = killed(options, "P1")
    assert (row["money_moved"], row["trace_refund"], row["ledger_rows"]) == (False, "intent only", 1)


def test_probe_killed_during_the_flush(scripted, options):
    _, row = killed(options, "P2")
    assert (row["money_moved"], row["spans_arrived"], row["ledger_rows"]) == (False, 0, 1)


def test_probe_sentry_does_not_answer_and_the_refund_goes_ahead(scripted, options):
    _, row = killed(options, "P3")
    assert (row["money_moved"], row["trace_refund"], row["ledger_rows"]) == (True, "neither", 1)
    assert float(row["intent_flush_ms"].split()[0]) >= 1900


def test_probe_connection_refused_loses_the_intent_and_the_refund_goes_ahead(scripted, options):
    with Recorder() as recorder:
        one_run(recorder, "c1", options(arm="C", kill="K2", refuse=True))
    run = compare.load(config.EVIDENCE / "runs" / "test" / "c1")
    row = compare.row(run)
    assert check_killed(run) == []
    assert (row["money_moved"], row["trace_refund"], row["ledger_rows"]) == (True, "neither", 1)
    assert row["decide_money_moved"] is True
    assert (
        float(row["intent_flush_ms"].split()[0]) < 1000
    )  # it fails fast: the agent cannot tell from the time
