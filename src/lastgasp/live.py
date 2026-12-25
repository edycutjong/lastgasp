"""Watch one run while it happens: every step of the agent, and whether it was sent before the process died.

python -m lastgasp.live --arm A --kill K2     one killed run and its replacement, step by step
python -m lastgasp.live ledger                the payment ledger of the latest run, for a second terminal

The steps come from the worker's own log, "sent" from the recorder, the money from the ledger. If there is a
DSN (see config.sentry_dsn) every envelope also goes on to Sentry; "sent" still means that the recorder has it, and what Sentry answered is in the
run's truth.json. The span around the whole run has no row of its own.
"""

import argparse
import json
import shutil
import sqlite3
import sys
import textwrap
import threading
import time
from collections import Counter
from pathlib import Path

from . import compare, config, run
from .agent import ARMS, KILL_POINTS
from .recorder import Recorder, read_spans

SETUPS = {"A": "default delivery", "B": "send after every step", "C": "note first"}
REDRAW_S = 0.1
PALE, DIM, RED, OFF = "\x1b[38;2;226;243;220m", "\x1b[38;2;133;150;139m", "\x1b[1;38;2;255;84;84m", "\x1b[0m"
COLOURS = {"sent": PALE, "never sent": RED}
WIDTH, STATUS = 56, 12


def steps(log: list[dict], spans: list[dict], now: float) -> list[dict]:
    """One process as rows: a time (the end of a model call, the start of a tool), the step, and what became of it."""
    arrived, seen, rows = Counter(compare.steps(spans)), Counter(), []
    killed = next((e["t"] for e in log if e["kind"] == "kill"), None)
    # what is already on the wire at the kill may still be read, so wait as long as the harness does
    lost = "never sent" if killed and now - killed > run.SETTLE_S else "waiting"

    def add(name: str, text: str, at: float, position: int | None = None) -> None:
        seen[name] += 1
        row = {"at": at, "text": text, "status": "sent" if arrived[name] >= seen[name] else lost}
        rows.insert(len(rows) if position is None else position, row)

    for event in log:
        kind, at = event["kind"], event["t"]
        if kind == "decide":
            add("decide did_money_move", f"did money move? {'yes' if event['money_moved'] else 'no'}", at)
        elif kind == "request":
            add("chat", f"model call {seen['chat'] + 1}" + ("" if event["ok"] else " failed"), at)
        elif kind == "tool":
            amount = event["arguments"].get("amount")
            add(event["name"], event["name"] + (f" ${amount}" if amount else ""), at)
        elif kind == "flush" and event["after"].startswith("intent "):
            add(event["after"], f"note: {event['after']}", at, len(rows) - 1)  # it left before its tool ran
        elif kind == "kill":
            rows.append({"at": at, "text": event["signal"], "status": "killed"})
    last = next((e["kind"] for e in reversed(log) if e["kind"] != "flush"), None)
    if last in ("start", "decide", "tool"):
        rows.append({"at": now, "text": f"model call {seen['chat'] + 1}", "status": "running"})
    return rows


def draw_steps(row: dict, zero: float) -> str:
    left = f"{row['at'] - zero:5.1f}  {row['text']}"
    if row["status"] == "killed":
        return f"{RED}{left} {'-' * (WIDTH - len(left) - 1)}{OFF}"
    colour = COLOURS.get(row["status"], DIM)
    return f"{DIM if row['status'] == 'running' else PALE}{left:<{WIDTH - STATUS}}{colour}{row['status']:>{STATUS}}{OFF}"


def screen(arm: str, logs: list[list[dict]], spans: list[dict], now: float, forwarded: bool) -> list[str]:
    """The whole view. `logs` holds the event log of each process so far."""
    lines = [f"{PALE}{config.TICKET_TEXT.partition(': ')[2]}{OFF}", ""]
    zero = logs[0][0]["t"] if logs[0] else now
    for number, log in enumerate(filter(None, logs), 1):
        title = f"PROCESS {number}: " + (SETUPS[arm] if number == 1 else "same ticket, again")
        asked = "TO SENTRY" if forwarded else "SENT?"
        lines += [""] if number > 1 else []
        lines.append(f"{DIM}{title:<{WIDTH - STATUS}}{asked:>{STATUS}}{OFF}")
        lines += [draw_steps(row, zero) for row in steps(log, compare.of_attempt(spans, number), now)]
        if log[-1]["kind"] == "finish":
            answer = f'To the customer: "{log[-1]["answer"]}"'
            lines += ["", *(f"{PALE}{part}{OFF}" for part in textwrap.wrap(answer, WIDTH))]
    return lines


def show(lines: list[str], before: list[str]) -> list[str]:
    if lines != before:
        sys.stdout.write("\x1b[H" + "".join(f"{line}\x1b[K\n" for line in lines) + "\x1b[J")
        sys.stdout.flush()
    return lines


def follow(options: argparse.Namespace) -> None:
    run_id = f"{options.batch}-{options.arm}-{options.kill}-{options.signal}-1"
    folder = config.DATA / options.batch / run_id
    shutil.rmtree(folder, ignore_errors=True)
    upstream = config.sentry_dsn()
    spans, before = [], []
    sys.stdout.write("\x1b[2J\x1b[?25l")
    try:
        with Recorder(upstream) as recorder:
            work = threading.Thread(target=run.one_run, args=(recorder, run_id, options), daemon=True)
            work.start()
            alive = True
            while alive:
                alive = work.is_alive()  # read first, so that the last picture is drawn after the last step
                try:
                    spans = read_spans(folder / "envelopes.jsonl")
                except json.JSONDecodeError:
                    pass  # an envelope is being written: keep the last picture
                logs = [run.events(folder, attempt) for attempt in (1, 2)]
                before = show(screen(options.arm, logs, spans, time.time(), bool(upstream)), before)
                time.sleep(REDRAW_S)
    finally:
        sys.stdout.write("\x1b[?25h")


def payments(folder: Path) -> list[int]:
    """The ledger as it is on disk, in cents. Read only: this view can never be the reason that money moved."""
    try:
        ledger = sqlite3.connect(f"file:{folder / 'ledger.db'}?mode=ro", uri=True)
        try:
            return [cents for (cents,) in ledger.execute("SELECT amount_cents FROM payments ORDER BY id")]
        finally:
            ledger.close()
    except sqlite3.OperationalError:
        return []  # not created yet


def started(folder: Path) -> float:
    try:
        return (folder / "ledger.db").stat().st_birthtime
    except (AttributeError, FileNotFoundError):  # no birth time on this system, or the run was just replaced
        return folder.stat().st_mtime if folder.exists() else 0.0


def draw_ledger(paid: list[int]) -> list[str]:
    lines = ["PAYMENTS OUT", ""]
    for number, cents in enumerate(paid, 1):
        lines += [f"\x1b[1;31m${cents / 100:.2f}{OFF}", f"refund {number}", ""]
    return lines + ([f"total ${sum(paid) / 100:.2f}"] if paid else ["none yet"])


def follow_ledger() -> None:
    before: list[str] = []
    sys.stdout.write("\x1b[2J\x1b[?25l")
    try:
        while True:
            folders = [f for f in (config.DATA / run.SCRATCH).glob("*") if (f / "ledger.db").exists()]
            newest = max(folders, key=started, default=None)
            before = show(draw_ledger(payments(newest) if newest else []), before)
            time.sleep(REDRAW_S / 2)
    except KeyboardInterrupt:
        pass
    finally:
        sys.stdout.write("\x1b[?25h")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("view", nargs="?", choices=["run", "ledger"], default="run")
    parser.add_argument("--arm", choices=list(ARMS), default="A")
    parser.add_argument("--kill", choices=list(KILL_POINTS), default="K2")
    parser.add_argument("--signal", choices=["SIGKILL", "SIGTERM"], default="SIGKILL")
    options = parser.parse_args()
    if options.view == "ledger":
        return follow_ledger()
    options.batch, options.model = run.SCRATCH, config.MAIN_MODEL
    follow(options)


if __name__ == "__main__":
    main()
