"""Checks over the saved evidence.

python -m lastgasp.check spans [batch]   clean runs: the right spans, tokens and rows
python -m lastgasp.check kills [batch]   killed runs: one per point, and the kill was real
"""

import sys

from . import compare
from .agent import KILL_POINTS
from .compare import of_attempt, steps

EXIT_CODES = {"SIGKILL": -9, "SIGTERM": -15}


def check_clean(run: dict) -> list[str]:
    truth, problems = run["truth"], []
    attempt = truth["attempts"][0]
    spans = run["arrived"]
    gen_ai = [s for s in spans if s["attributes"].get("sentry.op", "").startswith("gen_ai.")]
    chats = [s for s in gen_ai if s["attributes"]["sentry.op"] == "gen_ai.chat"]
    tools = [s for s in gen_ai if s["attributes"]["sentry.op"] == "gen_ai.execute_tool"]
    roots = [s for s in gen_ai if s["attributes"]["sentry.op"] == "gen_ai.invoke_agent"]
    requests = [e for e in attempt["events"] if e["kind"] == "request"]
    calls = [e for e in attempt["events"] if e["kind"] == "tool"]
    after = attempt["after"]

    def expect(condition: bool, message: str) -> None:
        if not condition:
            problems.append(message)

    expect(attempt["exit"] == 0, f"exit code {attempt['exit']}")
    expect([p["amount_cents"] for p in after["ledger"]] == [1800], f"ledger {after['ledger']}")
    expect(len(after["outbox"]) == 1, f"{len(after['outbox'])} receipts")
    expect(len(roots) == 1, f"{len(roots)} invoke_agent spans")
    expect(len(chats) == len(requests), f"{len(chats)} chat spans for {len(requests)} model requests")
    expect(len(tools) == len(calls), f"{len(tools)} execute_tool spans for {len(calls)} tool calls")
    for name in ("input_tokens", "output_tokens"):
        expect(
            all(s["attributes"].get(f"gen_ai.usage.{name}", 0) > 0 for s in chats),
            f"a chat span has no {name}",
        )
    conversations = {s["attributes"].get("gen_ai.conversation.id") for s in gen_ai}
    expect(len(conversations) == 1 and None not in conversations, f"conversation ids {conversations}")
    expect(len({s["trace_id"] for s in spans}) == 1, "more than one trace")
    lost = {s["span_id"] for s in run["ended"]} - {s["span_id"] for s in spans}
    expect(not lost, f"{len(lost)} ended spans did not arrive")
    return problems


def check_killed(run: dict) -> list[str]:
    truth, problems = run["truth"], []
    point, first = truth["kill"], truth["attempts"][0]
    moved, receipt = bool(first["after"]["ledger"]), bool(first["after"]["outbox"])

    def expect(condition: bool, message: str) -> None:
        if not condition:
            problems.append(message)

    expect(first["exit"] == EXIT_CODES[truth["signal"]], f"exit code {first['exit']}")
    expect(
        any(e["kind"] == "kill" and e["point"] == point for e in first["events"]),
        "the kill point was not reached",
    )
    expect(moved == (point != "K1"), f"money moved: {moved}")
    expect(receipt == (point in ("K4", "K5")), f"receipt written: {receipt}")
    expect(
        bool(first["after"]["order_refunds"]) == (point not in ("K1", "K2")), "order row in the wrong state"
    )
    expect("invoke_agent" not in steps(of_attempt(run["arrived"], 1)), "the dead run sent its root span")
    expect(
        len(truth["attempts"]) == 2 and truth["attempts"][1]["exit"] == 0, "the restarted run did not finish"
    )
    return problems


def reached(run: dict) -> bool:
    return any(e["kind"] == "kill" for e in run["truth"]["attempts"][0]["events"])


def report(batch: str, check) -> tuple[list[dict], int]:
    seen, failures = [], 0
    for folder in compare.runs(batch):
        run = compare.load(folder)
        if run["truth"]["kill"] and not reached(run):
            print("miss", folder.name, "the model never got to the kill point")
            continue
        problems = check(run)
        failures += bool(problems)
        print("FAIL" if problems else "ok  ", folder.name, "; ".join(problems))
        if not problems:
            seen.append(run)
    return seen, failures


def main() -> int:
    if len(sys.argv) < 2 or sys.argv[1] not in ("spans", "kills"):
        print(__doc__)
        return 2
    if sys.argv[1] == "spans":
        good, failures = report(sys.argv[2] if len(sys.argv) > 2 else "clean", check_clean)
        print(f"{len(good)} clean runs good, {failures} failed")
        return int(failures > 0 or len(good) < 5)
    good, failures = report(sys.argv[2] if len(sys.argv) > 2 else "hand", check_killed)
    missing = sorted(set(KILL_POINTS) - {run["truth"]["kill"] for run in good})
    print(f"{len(good)} killed runs good, {failures} failed, points without a run: {missing or 'none'}")
    return int(failures > 0 or bool(missing))


if __name__ == "__main__":
    sys.exit(main())
