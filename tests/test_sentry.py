"""Reading Sentry back and the dead-run probe. Real SDK, real worker process, real kill; scripted model, no Sentry."""

import socket
from pathlib import Path

import pytest
from conftest import API_KEY

from lastgasp import compare, cron, run, sentry_api, shown
from lastgasp.recorder import Recorder, scan


def test_api_address_comes_from_the_dsn():
    assert sentry_api.where("https://k@o12.ingest.us.sentry.io/34") == (
        "https://us.sentry.io/api/0",
        "12",
        "34",
    )
    assert sentry_api.where("https://k@o12.ingest.sentry.io/34") == ("https://sentry.io/api/0", "12", "34")
    with pytest.raises(sentry_api.SentryError):
        sentry_api.where("http://k@127.0.0.1:9000/1")


def test_next_page_only_when_it_holds_results():
    link = '<u?cursor=0:0:1>; rel="previous"; results="false"; cursor="0:0:1", <u>; rel="next"; results="{}"; cursor="0:100:0"'
    assert sentry_api.next_cursor(link.format("true")) == "0:100:0"
    assert sentry_api.next_cursor(link.format("false")) is None
    assert sentry_api.next_cursor("") is None


def test_comparison_counts_what_sentry_does_not_show(scripted, options):
    with Recorder() as recorder:
        run.one_run(recorder, "test-C-K2-1", options(arm="C", kill="K2"))
    found = compare.load(run.evidence_folder("test", "test-C-K2-1"))
    found["truth"]["forwarded"] = [{"status": 200, "ms": 1}]
    rows = [
        {
            "id": s["span_id"],
            "trace": s["trace_id"],
            "span.op": s["attributes"].get("sentry.op"),
            "span.description": s["name"],
        }
        for s in found["arrived"]
    ]
    by_trace = {}
    for row in rows:
        by_trace.setdefault(row["trace"], []).append(row)

    same = shown.compare_run(found, by_trace)
    assert (same["left_not_shown"], same["shown_not_left"]) == (0, 0)
    assert same["refund_sign_left"] == same["refund_sign_shown"] == "note"
    assert same["dead_root_shown"] is False

    without_note = {
        t: [r for r in found_ if r["span.op"] != "lastgasp.intent"] for t, found_ in by_trace.items()
    }
    fewer = shown.compare_run(found, without_note)
    assert fewer["left_not_shown"] > 0
    assert (fewer["refund_sign_left"], fewer["refund_sign_shown"]) == ("note", "none")


@pytest.mark.parametrize(
    ("kill", "sent"), [(None, ["in_progress", "ok"]), ("K2", ["in_progress"])], ids=["clean", "killed"]
)
def test_a_killed_run_never_closes_its_check_in(scripted, options, kill, sent):
    run_id = f"cron-{'dead' if kill else 'ok'}-1"
    with Recorder() as recorder:
        truth = run.one_run(
            recorder,
            run_id,
            options(batch=cron.BATCH, kill=kill, worker="lastgasp.cron_worker", redeliver=False),
        )
    assert len(truth["attempts"]) == 1
    left = cron.check_ins(run_id)
    assert [c["status"] for c in left] == sent
    assert {c["check_in_id"] for c in left} == {left[0]["check_in_id"]}
    assert left[0]["monitor_config"]["max_runtime"] == 1
    envelopes = (run.evidence_folder(cron.BATCH, run_id) / "envelopes.jsonl").read_text()
    assert scan(envelopes, [API_KEY, socket.gethostname(), str(Path.home())]) == []

    found = cron.row(run_id, None, None)
    assert found["check_ins_left"] == " ".join(sent)
    assert bool(found["killed_utc"]) == bool(kill)


class FakeApi:
    organisation, project = "1", "2"

    def __init__(self, check_in_id: str, issues: list[dict]):
        self.check_in_id, self.issues = check_in_id, issues

    def get(self, path, params=None):
        if path.endswith("/checkins/"):
            return [{"id": self.check_in_id, "status": "timeout"}], None
        return self.issues, None


def test_probe_row_reads_status_and_issue_time(scripted, options):
    with Recorder() as recorder:
        truth = run.one_run(
            recorder,
            "cron-dead-1",
            options(batch=cron.BATCH, kill="K2", worker="lastgasp.cron_worker", redeliver=False),
        )
    killed = next(e["t"] for e in truth["attempts"][0]["events"] if e["kind"] == "kill")
    check_in = cron.check_ins("cron-dead-1")[0]["check_in_id"]
    issues = [{"count": "1", "lastSeen": cron.utc(killed + 90).replace(" ", "T") + "Z"}]
    found = cron.row("cron-dead-1", FakeApi(check_in, issues), 0)
    assert found["check_ins_in_sentry"] == "timeout"
    assert found["issue_events_after"] == 1
    assert 88 <= found["s_kill_to_issue"] <= 91
    assert cron.row("cron-dead-1", FakeApi(check_in, issues), 1)["s_kill_to_issue"] == ""
