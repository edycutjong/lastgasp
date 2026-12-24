"""Put the trace that arrived next to what really happened. One saved run in, one row out.

python -m lastgasp.compare hand            the rows of a batch as CSV
python -m lastgasp.compare hand --short    the same runs as a few readable lines each
"""

import csv
import itertools
import json
import sys
import time
from pathlib import Path

from . import config
from .agent import SIDE_EFFECTS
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


def asked_for(spans: list[dict], tool: str) -> bool:
    """Did a `chat` span that arrived carry the model's call of this tool? A request is not proof that it ran."""
    replies = (s["attributes"].get("gen_ai.response.text", "") for s in spans if step(s) == "chat")
    return any(f'"name": "{tool}"' in reply for reply in map(str, replies))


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
    asked = [s["end_timestamp"] for s in ended if step(s) == "chat"]
    last = truth["attempts"][-1]["after"]
    begin = next((e["t"] for e in first["events"] if e["kind"] == "start"), None)
    return {
        "run_id": truth["run_id"],
        "batch": truth["batch"],
        "started_utc": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(first["started"])),
        "arm": truth["arm"],
        "kill": truth["kill"] or "",
        "signal": truth["signal"] or "",
        "exit": first["exit"],
        "model": truth["model"],
        "sentry_sdk": truth["sentry_sdk"],
        "outcome": outcome(truth),
        "sent_to_sentry": bool(truth["forwarded"]),
        "refused": truth.get("refused", False),
        "kill_reached": kill is not None,
        "killed_at_s": truth.get("killed_at_s") or "",
        "step_hit": step_hit(truth) if kill and truth.get("killed_at_s") else "",
        "s_start_to_kill": round(kill["t"] - begin, 2) if kill else "",
        "s_first_span_to_kill": round(kill["t"] - ended[0]["end_timestamp"], 2) if kill and ended else "",
        "ms_last_chat_to_kill": round((kill["t"] - asked[-1]) * 1000, 1) if kill and asked else "",
        "chat_s": " ".join(f"{e['s']:.1f}" for e in first["events"] if e["kind"] == "request"),
        "spans_ended": len(ended),
        "spans_arrived": len({s["span_id"] for s in arrived}),
        "steps_ended": " > ".join(steps(ended)),
        "steps_arrived": " > ".join(steps(arrived)) or "none",
        "money_moved": bool(first["after"]["ledger"]),
        "trace_refund": evidence_of(arrived, "issue_refund"),
        "trace_asked_refund": asked_for(arrived, "issue_refund"),
        "receipt_written": bool(first["after"]["outbox"]),
        "trace_receipt": evidence_of(arrived, "send_receipt") if first["after"]["outbox"] else "",
        "refunds_attempted": sum(e["kind"] == "tool" and e["name"] == "issue_refund" for e in log),
        "ledger_rows": len(last["ledger"]),
        "ledger_usd": sum(p["amount_cents"] for p in last["ledger"]) / 100,
        "payments": " ".join(f"{p['amount_cents'] / 100:.2f}" for p in last["ledger"]),
        "receipts": len(last["outbox"]),
        "requests": len(requests),
        **tokens("", chats),
        **tokens("restart_", of_attempt(chats, 2)),
        "restart_requests": sum(s["attributes"].get("lastgasp.attempt") == 2 for s in chats),
        "restart_refund_calls": sum(
            e["kind"] == "tool" and e["name"] == "issue_refund"
            for a in truth["attempts"][1:]
            for e in a["events"]
        ),
        "dead_root_arrived": "invoke_agent" in steps(arrived),
        "restart_links_to": link_target(run),
        "decide_money_moved": next(
            (
                s["attributes"]["lastgasp.money_moved"]
                for s in run["arrived"]
                if step(s) == "decide did_money_move"
            ),
            "",
        ),
        "order_repaired": any(e["kind"] == "decide" and e["repaired"] for e in log),
        "last_answer": next((e["answer"] for e in reversed(log) if e["kind"] == "finish"), "") or "",
        "agent_spans": sum(1 for s in run["ended"] if step(s)),
        "intent_flush_ms": " ".join(
            f"{e['ms']:.1f}" for e in log if e["kind"] == "flush" and e.get("after", "").startswith("intent")
        ),
        "code": truth.get("code", ""),
    }


def link_target(run: dict) -> str:
    """The span of the dead run that the restarted run links to, if the restart has a link."""
    roots = [s for s in of_attempt(run["arrived"], 2) if step(s) == "invoke_agent"]
    links = [link["span_id"] for root in roots for link in root.get("links") or []]
    names = {s["span_id"]: step(s) for s in of_attempt(run["arrived"], 1)}
    return names.get(links[0], "a span that never arrived") if links else ""


def step_hit(truth: dict) -> str:
    """What the worker was doing when a kill from outside landed, read from its own event log."""
    before = list(itertools.takewhile(lambda e: e["kind"] != "kill", truth["attempts"][0]["events"]))
    calls = 1 + sum(e["kind"] == "request" for e in before)
    last = before[-1]
    if last["kind"] == "finish":
        return "after the last step"
    if last["kind"] == "request":
        return f"between model call {calls - 1} and the next step"
    if last["kind"] == "tool" and truth["arm"] == "C" and last["name"] in SIDE_EFFECTS:
        return f"the flush before {last['name']}"  # its flush had not been logged yet
    return f"model call {calls}"


def tokens(prefix: str, chats: list[dict]) -> dict:
    return {
        f"{prefix}tokens_{short}": sum(s["attributes"].get(f"gen_ai.usage.{name}", 0) for s in chats)
        for short, name in (("in", "input_tokens"), ("out", "output_tokens"))
    }


def short(found: dict) -> str:
    """One run for a human: what ended inside the process, what got out, and what the ledger says."""
    lines = [
        f"{found['run_id']}  ({found['outcome']})",
        f"  ended before the process died  {found['steps_ended'] or 'none'}",
        f"  arrived at the recorder        {found['steps_arrived']}",
    ]
    if found["kill"]:
        moved = "yes" if found["money_moved"] else "no"
        sign = "none" if found["trace_refund"] == "neither" else found["trace_refund"]
        lines.append(f"  money moved before the kill    {moved}")
        lines.append(f"  refund in that trace           {sign}")
    count = found["ledger_rows"]
    lines.append(
        f"  ledger at the end              {count} refund{'' if count == 1 else 's'}, ${found['ledger_usd']:.2f}"
    )
    return "\n".join(lines)


def main() -> None:
    arguments = [a for a in sys.argv[1:] if a != "--short"]
    batch = arguments[0] if arguments else "scratch"
    rows = [row(load(folder)) for folder in runs(batch)]
    if not rows:
        sys.exit(f"no runs in {batch}")
    if "--short" in sys.argv:
        print("\n\n".join(map(short, rows)))
        return
    writer = csv.DictWriter(sys.stdout, fieldnames=list(rows[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)


if __name__ == "__main__":
    main()
