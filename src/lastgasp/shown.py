"""What left the process, next to what Sentry holds for the same traces.

python -m lastgasp.shown published held-out-forwarded     writes evidence/compare.csv
python -m lastgasp.shown --preflight                      only checks that the token can read what is needed

Sentry holds the spans of a trace whose root never came for a while before it stores them. So the command waits
until the last envelope is five minutes old, then reads again and again until two reads a minute apart agree.

One row for each saved run that was forwarded. "Left" means the envelopes the recorder received from the worker;
"shown" means the rows Sentry's API returns for the same trace ids.
"""

import json
import sys
import time

from . import compare
from .recorder import read_items
from .report import write_csv
from .sentry_api import Api

FIELDS = ["id", "trace", "span.op", "span.description", "timestamp", "span.status", "gen_ai.operation.type"]
TRACES_PER_QUERY = 5  # about fifty spans: one page
SETTLE_AFTER_SEND_S = 300
BETWEEN_READS_S = 60
MAX_READS = 12
SIDE_EFFECT = "issue_refund"
ERROR_STATUSES = ("error", "internal_error")  # what the dashboard's Tool Errors widget filters on


def forwarded_runs(batches: list[str]) -> list[dict]:
    runs = [compare.load(folder) for batch in batches for folder in compare.runs(batch)]
    return [run for run in runs if run["truth"]["forwarded"]]


def names_refund(op: str | None, name: str | None) -> str | None:
    """Whether one span says something about the refund: `span` for the tool call, `note` for the intent."""
    if op == "gen_ai.execute_tool" and name == f"execute_tool {SIDE_EFFECT}":
        return "span"
    return "note" if op == "lastgasp.intent" and name == f"intent {SIDE_EFFECT}" else None


def sign(found: set) -> str:
    return "span" if "span" in found else "note" if "note" in found else "none"


def counted(shown: list[dict], kind: str, name: str | None = None) -> int:
    """Spans Sentry's Agents pages would count: they select on `gen_ai.operation.type`, not on the span's name."""
    return sum(
        r.get("gen_ai.operation.type") == kind and name in (None, r["span.description"]) for r in shown
    )


def compare_run(run: dict, shown_by_trace: dict[str, list[dict]]) -> dict:
    truth, left = run["truth"], {s["span_id"]: s for s in run["arrived"]}
    traces = sorted({s["trace_id"] for s in left.values()})
    shown = {row["id"]: row for trace in traces for row in shown_by_trace.get(trace, [])}
    dead = {s["trace_id"] for s in compare.of_attempt(run["arrived"], 1)} if truth["kill"] else set()
    dead_shown = [row for row in shown.values() if row["trace"] in dead]
    refused = [f["status"] for f in truth["forwarded"] if f["status"] != 200]
    return {
        "batch": truth["batch"],
        "run_id": truth["run_id"],
        "arm": truth["arm"],
        "kill": truth["kill"] or "",
        "signal": truth["signal"] or "",
        "outcome": compare.outcome(truth),
        "envelopes_refused": len(refused),
        "traces": len(traces),
        "spans_left": len(left),
        "spans_shown": len(shown),
        "left_not_shown": len(left.keys() - shown.keys()),
        "shown_not_left": len(shown.keys() - left.keys()),
        "dead_spans_left": len(compare.of_attempt(run["arrived"], 1)) if truth["kill"] else "",
        "dead_spans_shown": len(dead_shown) if truth["kill"] else "",
        "dead_root_left": "invoke_agent" in compare.steps(compare.of_attempt(run["arrived"], 1))
        if dead
        else "",
        "dead_root_shown": any(r["span.op"] == "gen_ai.invoke_agent" for r in dead_shown) if dead else "",
        "money_moved": bool(truth["attempts"][0]["after"]["ledger"]),
        "processes": len(truth["attempts"]),
        "agent_runs_counted": counted(list(shown.values()), "agent"),
        "ledger_refunds": len(truth["attempts"][-1]["after"]["ledger"]),
        "refund_calls_counted": counted(list(shown.values()), "tool", f"execute_tool {SIDE_EFFECT}"),
        "error_spans": sum(r.get("span.status") in ERROR_STATUSES for r in shown.values()),
        "refund_sign_left": sign(
            {
                names_refund(s["attributes"].get("sentry.op"), s["name"])
                for s in compare.of_attempt(run["arrived"], 1)
            }
        ),
        "refund_sign_shown": sign(
            {
                names_refund(r["span.op"], r["span.description"])
                for r in (dead_shown if truth["kill"] else shown.values())
            }
        ),
    }


def fetch(api: Api, runs: list[dict]) -> dict[str, list[dict]]:
    traces = sorted({s["trace_id"] for run in runs for s in run["arrived"]})
    by_trace: dict[str, list[dict]] = {}
    for start in range(0, len(traces), TRACES_PER_QUERY):
        for row in api.spans(traces[start : start + TRACES_PER_QUERY], FIELDS):
            row["id"], row["trace"] = plain(row["id"]), plain(row["trace"])
            by_trace.setdefault(row["trace"], []).append(row)
    return by_trace


def plain(identifier: str) -> str:
    return identifier.replace("-", "").lower()


def last_sent(batches: list[str]) -> float:
    """When the recorder received the newest envelope of these batches."""
    newest = 0.0
    for batch in batches:
        for folder in compare.runs(batch):
            for line in (folder / "envelopes.jsonl").read_text().splitlines():
                envelope = json.loads(line)
                if any(header["type"] == "span" for header, _ in read_items(envelope["envelope"])):
                    newest = max(newest, envelope["received"])
    return newest


def settled(api: Api, runs: list[dict]) -> dict[str, list[dict]]:
    """Read until two reads a minute apart return the same spans."""
    before = None
    for _ in range(MAX_READS):
        found = fetch(api, runs)
        ids = {row["id"] for rows in found.values() for row in rows}
        print(time.strftime("%H:%M:%S"), f"Sentry returns {len(ids)} spans", flush=True)
        if ids == before:
            return found
        before = ids
        time.sleep(BETWEEN_READS_S)
    sys.exit("Sentry's answer was still changing; run this again later")


def preflight(api: Api) -> None:
    """One request of each kind, so that a wrong token or field name shows before any free quota is spent."""
    api.spans(["0" * 32], FIELDS)
    organisation = f"/organizations/{api.organisation}"
    api.get(f"{organisation}/issues/", [("query", "monitor.slug:lastgasp-run"), ("project", api.project)])
    print("the token can read spans and issues")


def main() -> int:
    if "--preflight" in sys.argv:
        preflight(Api())
        return 0
    batches = sys.argv[1:] or ["published", "held-out-forwarded"]
    runs = forwarded_runs(batches)
    if not runs:
        sys.exit(f"no forwarded runs in {', '.join(batches)}")
    wait = last_sent(batches) + SETTLE_AFTER_SEND_S - time.time()
    if wait > 0:
        print(f"waiting {wait:.0f} s for Sentry to store the newest traces", flush=True)
        time.sleep(wait)
    shown = settled(Api(), runs)
    if not any(shown.values()):
        sys.exit("Sentry returned no span at all: nothing written. Check the project and the token.")
    rows = [compare_run(run, shown) for run in runs]
    write_csv("compare.csv", rows)
    totals = {k: sum(r[k] for r in rows) for k in ("spans_left", "spans_shown", "left_not_shown")}
    print(f"{len(rows)} runs; {totals}")
    for row in rows:
        if row["left_not_shown"] or row["shown_not_left"]:
            print(f"  {row['run_id']}: left {row['spans_left']}, shown {row['spans_shown']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
