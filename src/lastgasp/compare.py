"""Put the trace that arrived next to what really happened. One saved run in, one row out.

python -m lastgasp.compare hand        the rows of a batch as CSV
"""

import csv
import json
import sys
from pathlib import Path

from . import config
from .recorder import read_spans

STEP_OPS = ("gen_ai.chat", "gen_ai.execute_tool", "lastgasp.intent", "lastgasp.decide", "gen_ai.invoke_agent")


def load(folder: Path) -> dict:
    ended = [json.loads(line) for line in (folder / "ended.jsonl").read_text().splitlines()]
    truth, arrived = json.loads((folder / "truth.json").read_text()), read_spans(folder / "envelopes.jsonl")
    mine = [s for s in arrived if s["attributes"].get("lastgasp.run_id") == truth["run_id"]]
    return {"truth": truth, "ended": ended, "arrived": mine, "foreign": len(arrived) - len(mine)}


def runs(batch: str) -> list[Path]:
    return sorted(p.parent for p in (config.EVIDENCE / "runs" / batch).glob("*/truth.json"))


def of_attempt(spans: list[dict], attempt: int) -> list[dict]:
    return [s for s in spans if s["attributes"].get("lastgasp.attempt") == attempt]


def step(span: dict) -> str | None:
    """The short name of an agent step, or None for the HTTP and subprocess spans the SDK adds."""
    op, attributes = span["attributes"].get("sentry.op"), span["attributes"]
    if op not in STEP_OPS:
        return None
    if op == "gen_ai.chat":
        return "chat"
    if op == "gen_ai.invoke_agent":
        return "invoke_agent"
    return attributes["gen_ai.tool.name"] if op == "gen_ai.execute_tool" else span["name"]


def steps(spans: list[dict]) -> list[str]:
    return [name for name in map(step, spans) if name]


def evidence_of(spans: list[dict], tool: str) -> str:
    """How the arrived trace shows a side effect: result, interrupted, intent only, or neither."""
    tool_spans = [s for s in spans if step(s) == tool]
    if any(json.loads(s["attributes"].get("gen_ai.tool.call.result", "{}")).get("ok") for s in tool_spans):
        return "result"
    if any("gen_ai.tool.call.result" not in s["attributes"] for s in tool_spans):
        return "interrupted"
    return "intent only" if f"intent {tool}" in steps(spans) else "neither"


def outcome(truth: dict) -> str:
    """`ok`, `unreached` (finished without passing the kill point), or what went wrong with the run itself."""
    exits = [a["exit"] for a in truth["attempts"]]
    events = [e for a in truth["attempts"] for e in a["events"]]
    if "timeout" in exits:
        return "timeout"
    if any(e["kind"] == "request" and not e["ok"] for e in events):
        return "provider error"
    killed = any(e["kind"] == "kill" for e in truth["attempts"][0]["events"])
    if any(code != 0 for code in (exits[1:] if killed else exits)):
        return f"crashed, exit codes {exits}"
    return "unreached" if truth["kill"] and not killed else "ok"


def row(run: dict) -> dict:
    truth, first = run["truth"], run["truth"]["attempts"][0]
    log = [e for a in truth["attempts"] for e in a["events"]]
    requests = [e for e in log if e["kind"] == "request"]
    kill = next((e for e in first["events"] if e["kind"] == "kill"), None)
    ended, arrived = of_attempt(run["ended"], 1), of_attempt(run["arrived"], 1)
    chats = [s for s in run["ended"] if step(s) == "chat"]
    last = truth["attempts"][-1]["after"]
    begin = next((e["t"] for e in first["events"] if e["kind"] == "start"), None)
    return {
        "run_id": truth["run_id"],
        "arm": truth["arm"],
        "kill": truth["kill"] or "",
        "signal": truth["signal"] or "",
        "exit": first["exit"],
        "model": truth["model"],
        "sentry_sdk": truth["sentry_sdk"],
        "outcome": outcome(truth),
        "kill_reached": kill is not None,
        "s_start_to_kill": round(kill["t"] - begin, 2) if kill else "",
        "s_first_span_to_kill": round(kill["t"] - ended[0]["end_timestamp"], 2) if kill and ended else "",
        "chat_s": " ".join(f"{e['s']:.1f}" for e in first["events"] if e["kind"] == "request"),
        "spans_ended": len(ended),
        "spans_arrived": len({s["span_id"] for s in arrived}),
        "steps_ended": " > ".join(steps(ended)),
        "steps_arrived": " > ".join(steps(arrived)) or "none",
        "money_moved": bool(first["after"]["ledger"]),
        "trace_refund": evidence_of(arrived, "issue_refund"),
        "receipt_written": bool(first["after"]["outbox"]),
        "trace_receipt": evidence_of(arrived, "send_receipt") if first["after"]["outbox"] else "",
        "refunds_attempted": sum(e["kind"] == "tool" and e["name"] == "issue_refund" for e in log),
        "ledger_rows": len(last["ledger"]),
        "ledger_usd": sum(p["amount_cents"] for p in last["ledger"]) / 100,
        "receipts": len(last["outbox"]),
        "requests": len(requests),
        "tokens_in": sum(s["attributes"].get("gen_ai.usage.input_tokens", 0) for s in chats),
        "tokens_out": sum(s["attributes"].get("gen_ai.usage.output_tokens", 0) for s in chats),
    }


def main() -> None:
    batch = sys.argv[1] if len(sys.argv) > 1 else "scratch"
    rows = [row(load(folder)) for folder in runs(batch)]
    if not rows:
        sys.exit(f"no runs in {batch}")
    writer = csv.DictWriter(sys.stdout, fieldnames=list(rows[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)


if __name__ == "__main__":
    main()
