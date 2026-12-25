"""Reading Sentry back and the dead-run probe. Real SDK, real worker process, real kill; scripted model, no Sentry."""

import argparse
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from conftest import API_KEY

from lastgasp import check, compare, config, cron, issues, report, run, sentry_api, shown, views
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
    rows = [as_sentry_row(s) for s in found["arrived"]]
    by_trace = {}
    for row in rows:
        by_trace.setdefault(row["trace"], []).append(row)

    same = shown.compare_run(found, by_trace)
    assert (same["left_not_shown"], same["shown_not_left"]) == (0, 0)
    assert same["refund_sign_left"] == same["refund_sign_shown"] == "note"
    assert same["dead_root_shown"] is False
    # two processes and one agent run to count: the dead one's invoke_agent span never left
    assert (same["processes"], same["agent_runs_counted"]) == (2, 1)
    assert same["ledger_refunds"] == same["refund_calls_counted"] == 1  # the call counted is the replay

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


def test_the_probe_row_and_the_table_say_what_sentry_answered(scripted, options):
    with Recorder() as recorder:
        run.one_run(
            recorder,
            "cron-dead-1",
            options(batch=cron.BATCH, kill="K2", worker="lastgasp.cron_worker", redeliver=False),
        )
    check_in = cron.check_ins("cron-dead-1")[0]["check_in_id"]
    found = cron.row("cron-dead-1", FakeApi(check_in, [{"count": "1"}]), 0)
    assert found["check_ins_in_sentry"] == "timeout"
    assert found["issue_events_after"] == 1
    assert report.new_event({**found, "s_kill_to_seen": 80}) == 80
    assert report.new_event({**found, "issue_events_before": 1}) == "no new event"
    assert report.new_event({**found, "issue_events_before": ""}) == "not read"
    assert report.what_happened(found) == "killed inside the refund, never restarted"


class PagedSpans(BaseHTTPRequestHandler):
    """Answers like Sentry's events endpoint: one rate limit, then two pages."""

    def do_GET(self):
        self.server.asked.append((self.path, self.headers["authorization"]))
        if len(self.server.asked) == 1:
            self.send_response(429)
            self.send_header("content-length", "0")
            self.end_headers()
            return
        second = "cursor=0%3A100%3A0" in self.path
        data = json.dumps({"data": [{"id": "b" if second else "a"}]}).encode()
        self.send_response(200)
        more = "false" if second else "true"
        self.send_header("link", f'<u>; rel="next"; results="{more}"; cursor="0:100:0"')
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_args):
        pass


def test_spans_follow_the_pages_and_wait_out_a_rate_limit(monkeypatch):
    server = ThreadingHTTPServer(("127.0.0.1", 0), PagedSpans)
    server.asked = []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(sentry_api.time, "sleep", lambda _seconds: None)
    api = sentry_api.Api("https://k@o12.ingest.us.sentry.io/34", "made-up-token")
    api.base = f"http://127.0.0.1:{server.server_port}/api/0"
    assert api.spans(["t1", "t2"], ["id"]) == [{"id": "a"}, {"id": "b"}]
    server.shutdown()
    path, auth = server.asked[-1]
    assert path.startswith("/api/0/organizations/12/events/?") and "trace%3A%5Bt1%2Ct2%5D" in path
    assert auth == "Bearer made-up-token"


def test_the_probe_command_runs_forwards_and_saves_its_row(scripted, monkeypatch):
    """The whole command against a second recorder standing in for Sentry, and a made-up API."""
    with Recorder() as fake_sentry:
        fake_sentry.output = config.DATA.parent / "forwarded.jsonl"
        monkeypatch.setenv("SENTRY_DSN", fake_sentry.dsn)
        monkeypatch.setattr(cron, "token", lambda: "made-up-token")
        monkeypatch.setattr(cron, "Api", lambda: FakeApi("", []))
        monkeypatch.setattr(cron, "POLL_S", 0.05)
        monkeypatch.setattr(cron, "WAIT_S", 0.2)
        monkeypatch.setattr("sys.argv", ["cron", "dead"])
        assert cron.main() == 0
        assert '"type":"check_in"' in fake_sentry.output.read_text().replace("\\", "").replace(" ", "")
    saved = cron.old_rows()
    assert saved["cron-dead-1"]["check_ins_left"] == "in_progress"
    assert saved["cron-dead-1"]["check_ins_in_sentry"] == "absent"
    assert "The dead-run alert" in "\n".join(report.section_cron())


def as_sentry_row(span: dict) -> dict:
    """One saved span as Sentry's API would return it, with the operation type Sentry derives from the name."""
    kinds = {"invoke_agent": "agent", "execute_tool": "tool", "chat": "ai_client"}
    return {
        "id": span["span_id"],
        "trace": span["trace_id"],
        "span.op": span["attributes"].get("sentry.op"),
        "span.description": span["name"],
        "span.status": "ok",
        "gen_ai.operation.type": kinds.get(span["attributes"].get("gen_ai.operation.name")),
    }


class StandInSpans:
    """Returns for each trace what the saved envelopes hold, as Sentry would if it lost nothing."""

    def __init__(self, runs: list[dict]):
        self.rows = [as_sentry_row(s) for found in runs for s in found["arrived"]]

    def spans(self, traces, _fields):
        return [dict(row) for row in self.rows if row["trace"] in traces]


def test_from_forwarded_runs_to_the_table_and_the_check(scripted, monkeypatch):
    with Recorder() as fake_sentry:
        fake_sentry.output = config.DATA.parent / "forwarded.jsonl"
        with Recorder(fake_sentry.dsn) as recorder:
            for arm in ("A", "C"):
                run.one_run(
                    recorder,
                    f"published-{arm}-K2-SIGKILL-1",
                    argparse.Namespace(
                        batch="published", arm=arm, kill="K2", signal="SIGKILL", model=config.MAIN_MODEL
                    ),
                )
    runs = shown.forwarded_runs(["published"])
    assert [r["truth"]["forwarded"][0]["status"] for r in runs] == [200, 200]
    monkeypatch.setattr(shown, "Api", lambda: StandInSpans(runs))
    monkeypatch.setattr(shown, "SETTLE_AFTER_SEND_S", 0)
    monkeypatch.setattr(shown, "BETWEEN_READS_S", 0)
    monkeypatch.setattr("sys.argv", ["shown", "published"])
    assert shown.main() == 0
    assert check.sentry() == 0

    rows = report.load_rows("published")
    assert report.sentry_agrees(rows)
    text = "\n".join(report.section_shown())
    assert "| `published` A | 1 |" in text and "| `published` C | 1 |" in text
    # arm A's killed run sent nothing at all, so only arm C's is a trace without its root
    assert "Dead runs whose root span never left: 1 of them sent at least one span" in text


class StandInConversations:
    """The list and one conversation's page, holding what the Conversations page would be given: AI spans only."""

    organisation, project = "1", "2"

    def __init__(self, ids: list[str]):
        self.ids = ids

    def get(self, path, params):
        if path.endswith("/ai-conversations/"):
            second = any(name == "cursor" for name, _ in params)
            entry = {
                "conversationId": self.ids[second],
                "llmCalls": 2,
                "toolCalls": 1,
                "errors": 0,
                "flow": [],
            }
            return [entry], None if second or len(self.ids) == 1 else "next"
        return {"spans": [{"span.op": "gen_ai.chat"}]}, None


def test_conversation_rows_say_how_the_dead_run_is_listed(scripted, options):
    with Recorder() as recorder:
        run.one_run(recorder, "test-C-K2-1", options(arm="C", kill="K2"))
    found = compare.load(run.evidence_folder("test", "test-C-K2-1"))
    dead = compare.of_attempt(found["arrived"], 1)
    api = StandInConversations([views.conversation_of(dead), "another"])
    listed = views.listed(api)
    assert len(listed) == 2  # both pages
    row = views.view_of(found, listed, api)
    assert row["dead_run_sent_ai_span"] and row["listed"] and row["shares_restarts_conversation"]
    assert (row["errors"], row["agent_named"]) == (0, False)
    assert (row["intents_sent"], row["intents_on_page"]) == (1, 0)
    plumbing = [{"attributes": {"sentry.op": "subprocess", "gen_ai.conversation.id": "x"}}]
    assert views.conversation_of(plumbing) is None


def test_issue_rows_keep_no_link_and_no_provider_error_body():
    listed = {
        "shortId": "P-2",
        "issueCategory": "error",
        "level": "error",
        "title": "InternalServerError: Error code: 502 - {'error': {'message': 'upstream'}}",
        "count": "1",
        "status": "unresolved",
        "firstSeen": "2026-12-25T00:17:31Z",
        "lastSeen": "2026-12-25T00:17:31Z",
        "permalink": "https://the-organisation.sentry.io/issues/1/",
    }

    class OneIssueOverTwoPages:
        organisation, project = "1", "2"

        def get(self, path, params):
            assert path == "/projects/1/2/issues/"
            assert ("query", "") in params  # resolved issues are listed too
            return ([listed], None) if ("cursor", "next") in params else ([], "next")

    rows = [issues.row_of(issue) for issue in issues.every_issue(OneIssueOverTwoPages())]

    assert [(r["title"], r["events"]) for r in rows] == [("InternalServerError: Error code: 502", 1)]
    assert "sentry.io" not in str(rows)
