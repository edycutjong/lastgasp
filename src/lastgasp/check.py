"""Checks over the saved evidence.

python -m lastgasp.check fix             arm C and the probes: one refund, no extra tool spans
python -m lastgasp.check frozen          held-out runs used the agent code of the tag `fix-frozen`
python -m lastgasp.check sentry          every forwarded run is in compare.csv
python -m lastgasp.check spans [batch]   clean runs: the right spans, tokens and rows
python -m lastgasp.check kills [batch]   killed runs: one per point, the kill was real, the recorder was listening
"""

import csv
import subprocess
import sys

from . import compare, config
from .agent import KILL_POINTS, PROBES, SIGTERM_EXIT_CODE
from .compare import of_attempt, steps

AGENT_CODE = [f"src/lastgasp/{name}.py" for name in ("agent", "tools", "tracing", "store", "config")]

EXIT_CODES = {"SIGKILL": -9, "SIGTERM": -15}


def undelivered(run: dict, attempt: int) -> list[str]:
    """A process that exits normally delivers everything it ended. If it did not, the recorder is broken, not Sentry."""
    ended, arrived = of_attempt(run["ended"], attempt), of_attempt(run["arrived"], attempt)
    lost = {s["span_id"] for s in ended} - {s["span_id"] for s in arrived}
    problems = [f"{len(lost)} spans of finished attempt {attempt} did not arrive"] if lost else []
    if "invoke_agent" not in steps(arrived):
        problems.append(f"finished attempt {attempt} has no root span")
    if run["foreign"]:
        problems.append(f"{run['foreign']} spans of another run")
    refused = [f["status"] for f in run["truth"]["forwarded"] or [] if f["status"] != 200]
    return problems + ([f"Sentry answered {refused}"] if refused else [])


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
    return problems + undelivered(run, 1)


def check_killed(run: dict) -> list[str]:
    truth, problems = run["truth"], []
    point, first = truth["kill"], truth["attempts"][0]
    moved, receipt = bool(first["after"]["ledger"]), bool(first["after"]["outbox"])

    def expect(condition: bool, message: str) -> None:
        if not condition:
            problems.append(message)

    handled = truth["arm"] == "C" and truth["signal"] == "SIGTERM"
    expect(
        first["exit"] == (SIGTERM_EXIT_CODE if handled else EXIT_CODES[truth["signal"]]),
        f"exit code {first['exit']}",
    )
    expect(
        any(e["kind"] == "kill" and e["point"] == point for e in first["events"]),
        "the kill point was not reached",
    )
    expect(moved == (point not in ("K1", "P1", "P2")), f"money moved: {moved}")
    expect(receipt == (point in ("K4", "K5")), f"receipt written: {receipt}")
    expect(
        bool(first["after"]["order_refunds"]) == (point in ("K3", "K4", "K5")), "order row in the wrong state"
    )
    expect(
        ("invoke_agent" in steps(of_attempt(run["arrived"], 1))) == handled,
        "the root span of the dead run arrived without a handler, or did not arrive with one",
    )
    expect(
        len(truth["attempts"]) == 2 and truth["attempts"][1]["exit"] == 0, "the restarted run did not finish"
    )
    return problems + undelivered(run, 2)


def report(batch: str, check) -> tuple[list[dict], int]:
    seen, failures = [], 0
    for folder in compare.runs(batch):
        run = compare.load(folder)
        result = compare.outcome(run["truth"])
        if result == "unreached":
            print("miss", folder.name, "never got to the kill point")
            continue
        if result == "provider error" and run["truth"]["kill"]:
            print("lost", folder.name, "the model provider failed; the grid ran another one")
            continue
        problems = check(run) if result == "ok" else [result]
        failures += bool(problems)
        print("FAIL" if problems else "ok  ", folder.name, "; ".join(problems))
        if not problems:
            seen.append(run)
    return seen, failures


def check_fix(run: dict) -> list[str]:
    """Arm C keeps its promises in every run that finished: one refund if one was asked for, and clean ops."""
    truth, spans, problems = run["truth"], run["ended"], []
    calls = [e for a in truth["attempts"] for e in a["events"] if e["kind"] == "tool"]
    rows = truth["attempts"][-1]["after"]["ledger"]
    if len(rows) > 1:
        problems.append(f"{len(rows)} ledger rows")
    if any(e["name"] == "issue_refund" for e in calls) and not rows:
        problems.append("a refund was asked for and the ledger is empty")
    own = [s["attributes"] for s in spans if s["attributes"].get("sentry.op", "").startswith("lastgasp.")]
    if any("gen_ai.operation.name" in attributes for attributes in own):
        problems.append("an intent or decide span carries a gen_ai operation")
    if not any(a["sentry.op"] == "lastgasp.intent" for a in own) and rows:
        problems.append("money moved without an intent span")
    if truth["kill"] is None:
        return problems + check_clean(run)
    return problems


def fix() -> int:
    seen = {}
    failures = 0
    for batch in (
        "published",
        "pilot",
        "probes",
        "clean",
        "clean-held-out",
        "held-out",
        "held-out-forwarded",
    ):
        for folder in compare.runs(batch):
            run = compare.load(folder)
            if run["truth"]["arm"] != "C" or compare.outcome(run["truth"]) not in ("ok", "unreached"):
                continue
            problems = check_fix(run)
            failures += bool(problems)
            if compare.outcome(run["truth"]) == "ok":
                kill = run["truth"]["kill"] or "clean"
                seen[kill] = seen.get(kill, 0) + 1
            if problems:
                print("FAIL", folder.name, "; ".join(problems))
    thin = [k for k in ("clean", *KILL_POINTS, *PROBES) if seen.get(k, 0) < 3]
    print(f"arm C runs good or bad: {seen}; {failures} failed; fewer than 3 runs: {thin or 'none'}")
    return int(failures > 0 or bool(thin))


def frozen() -> int:
    def git(*arguments: str) -> int:
        return subprocess.run(["git", "-C", str(config.ROOT), *arguments], check=False).returncode

    failures, commits = 0, {}
    for batch in ("held-out", "held-out-forwarded"):
        for folder in compare.runs(batch):
            code = compare.load(folder)["truth"].get("code", "")
            commits.setdefault(code, []).append(folder.name)
    for code, names in commits.items():
        good = (
            "+" not in code
            and git("merge-base", "--is-ancestor", "fix-frozen", code) == 0
            and git("diff", "--quiet", "fix-frozen", code, "--", *AGENT_CODE) == 0
        )
        failures += not good
        print("ok  " if good else "FAIL", code, f"{len(names)} held-out runs")
    return int(failures > 0 or not commits)


def sentry() -> int:
    """Every run that was forwarded has its row in compare.csv. The differences it holds are findings, not errors."""
    path = config.EVIDENCE / "compare.csv"
    rows = {r["run_id"]: r for r in csv.DictReader(path.open())} if path.exists() else {}
    forwarded = [
        folder.name
        for batch in ("published", "held-out-forwarded")
        for folder in compare.runs(batch)
        if compare.load(folder)["truth"]["forwarded"]
    ]
    missing = [name for name in forwarded if name not in rows]
    for name in missing:
        print("FAIL", name, "is not in compare.csv")
    differ = [r for r in rows.values() if int(r["left_not_shown"]) or int(r["shown_not_left"])]
    print(
        f"{len(forwarded)} forwarded runs, {len(missing)} missing; {len(differ)} differ between sent and shown"
    )
    return int(bool(missing) or not forwarded)


def main() -> int:
    if len(sys.argv) < 2 or sys.argv[1] not in ("spans", "kills", "fix", "frozen", "sentry"):
        print(__doc__)
        return 2
    if sys.argv[1] in ("fix", "frozen", "sentry"):
        return {"fix": fix, "frozen": frozen, "sentry": sentry}[sys.argv[1]]()
    if sys.argv[1] == "spans":
        batch = sys.argv[2] if len(sys.argv) > 2 else "clean"
        good, failures = report(batch, check_clean)
        print(f"{len(good)} clean runs good, {failures} failed")
        return int(failures > 0 or len(good) < (5 if batch == "clean" else 1))
    good, failures = report(sys.argv[2] if len(sys.argv) > 2 else "hand", check_killed)
    points = PROBES if sys.argv[2:] == ["probes"] else KILL_POINTS
    missing = sorted(set(points) - {run["truth"]["kill"] for run in good})
    print(f"{len(good)} killed runs good, {failures} failed, points without a run: {missing or 'none'}")
    return int(failures > 0 or bool(missing))


if __name__ == "__main__":
    sys.exit(main())
