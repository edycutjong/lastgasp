"""What left the process, next to what Sentry holds for the same traces.

python -m lastgasp.shown published held-out-forwarded     writes evidence/compare.csv

One row for each saved run that was forwarded. "Left" means the envelopes the recorder received from the worker;
"shown" means the rows Sentry's API returns for the same trace ids.
"""

import sys

from . import compare
from .report import write_csv
from .sentry_api import Api

FIELDS = ["id", "trace", "span.op", "span.description"]
TRACES_PER_QUERY = 20
SIDE_EFFECT = "issue_refund"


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
        "dead_root_shown": any(r["span.op"] == "gen_ai.invoke_agent" for r in dead_shown) if dead else "",
        "money_moved": bool(truth["attempts"][0]["after"]["ledger"]),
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
            by_trace.setdefault(row["trace"], []).append(row)
    return by_trace


def main() -> int:
    batches = sys.argv[1:] or ["published", "held-out-forwarded"]
    runs = forwarded_runs(batches)
    if not runs:
        sys.exit(f"no forwarded runs in {', '.join(batches)}")
    shown = fetch(Api(), runs)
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
