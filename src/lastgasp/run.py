"""Start the worker, let it die (or not), deliver the ticket again, and save what happened.

python -m lastgasp.run --clean 5                    five runs that nobody kills
python -m lastgasp.run --arm A --kill K2 --signal SIGKILL

Runs land in evidence/runs/scratch, which git ignores, unless --batch names a batch to keep. A kept run is never
overwritten.
"""

import argparse
import json
import platform
import shutil
import signal
import socket
import subprocess
import sys
import time
from importlib.metadata import version
from pathlib import Path

from . import config
from .agent import ARMS, KILL_POINTS, PROBES
from .recorder import Recorder
from .store import Store

SCRATCH = "scratch"
SETTLE_S = 0.5  # time for bytes already on the wire to be read after a kill
RUN_TIMEOUT_S = 300
FROM_OUTSIDE = "time"  # held-out runs: killed by the harness at a set second, not at a kill point
SILENT_RECORDER = ("P2", "P3")  # probes in which the first attempt talks to a server that never answers


def unused_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def start_worker(folder: Path, dsn: str, run_id: str, attempt: int, options: argparse.Namespace, kill: bool):
    command = [sys.executable, "-m", getattr(options, "worker", "lastgasp.agent"), str(folder)]
    command += ["--run-id", run_id, "--arm", options.arm]
    command += ["--attempt", str(attempt), "--model", options.model, "--dsn", dsn]
    outside = kill and options.kill == FROM_OUTSIDE
    if kill and not outside:
        command += ["--kill", options.kill, "--signal", options.signal]
    with (folder / f"stderr-{attempt}.log").open("w") as errors:
        try:
            worker = subprocess.Popen(command, stderr=errors)
            if outside:
                kill_from_outside(worker, folder, options)
            code = worker.wait(timeout=RUN_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            worker.kill()
            worker.wait()
            code = "timeout"
    time.sleep(SETTLE_S)
    return code


def kill_from_outside(worker: subprocess.Popen, folder: Path, options: argparse.Namespace) -> None:
    """Send the signal `options.at_s` seconds after the worker logged its start, wherever it is by then."""
    while not (started := [e for e in events(folder, 1) if e["kind"] == "start"]):
        if worker.poll() is not None:
            return
        time.sleep(0.002)
    time.sleep(max(0.0, started[0]["t"] + options.at_s - time.time()))
    if worker.poll() is None:
        note = {"t": time.time(), "kind": "kill", "point": FROM_OUTSIDE, "signal": options.signal}
        worker.send_signal(getattr(signal, options.signal))
        with (folder / "events-1.jsonl").open("a") as log:
            log.write(json.dumps(note) + "\n")


def events(folder: Path, attempt: int) -> list[dict]:
    path = folder / f"events-{attempt}.jsonl"
    if not path.exists():
        return []
    # a line that is still being written has no newline yet
    lines = [json.loads(line) for line in path.read_text().splitlines(keepends=True) if line.endswith("\n")]
    return sorted(lines, key=lambda e: e["t"])


def one_run(recorder: Recorder, run_id: str, options: argparse.Namespace) -> dict:
    if options.batch != SCRATCH and evidence_folder(options.batch, run_id).exists():
        raise SystemExit(f"{run_id} is already saved; pick another --batch or --first")
    folder = config.DATA / options.batch / run_id
    if folder.exists():
        shutil.rmtree(folder)
    store = Store.create(folder)
    recorder.output = folder / "envelopes.jsonl"
    recorder.output.touch()

    attempts, refused = [], getattr(options, "refuse", False)
    redeliver = options.kill and getattr(options, "redeliver", True)
    for attempt in (1, 2) if redeliver else (1,):
        started = time.time()
        dsn = f"http://refused@127.0.0.1:{unused_port()}/1" if refused and attempt == 1 else recorder.dsn
        if attempt == 1 and options.kill in SILENT_RECORDER:
            recorder.answering.clear()
        code = start_worker(folder, dsn, run_id, attempt, options, kill=bool(options.kill) and attempt == 1)
        recorder.answering.set()
        log = events(folder, attempt)
        attempts.append(
            {"attempt": attempt, "started": started, "exit": code, "events": log, "after": store.snapshot()}
        )
        if any(e["kind"] == "request" and not e["ok"] for e in log):
            break  # the provider failed: keep the evidence, deliver nothing more
        if attempt == 1 and options.kill and not any(e["kind"] == "kill" for e in log):
            break  # the model never got to the kill point and the ticket is finished: nothing to deliver again
    store.close()

    truth = {
        "run_id": run_id,
        "batch": options.batch,
        "arm": options.arm,
        "kill": options.kill,
        "signal": options.signal if options.kill else None,
        "platform": platform.platform(),
        "refused": refused,
        "killed_at_s": getattr(options, "at_s", None),
        "model": config.MODELS[options.model].model,
        "provider": config.MODELS[options.model].provider,
        "sentry_sdk": version("sentry-sdk"),
        "openai": version("openai"),
        "code": code_version(),
        "forwarded": recorder.forwarded() if recorder.upstream else False,
        "attempts": attempts,
    }
    save(folder, truth)
    return truth


def code_version() -> str:
    """The commit that made this run, with a mark if the source had uncommitted changes."""

    def git(*arguments: str) -> str:
        return subprocess.run(
            ["git", "-C", str(config.ROOT), *arguments], capture_output=True, text=True, check=True
        ).stdout.strip()

    return git("rev-parse", "--short=10", "HEAD") + ("+changes" if git("status", "--short", "src") else "")


def evidence_folder(batch: str, run_id: str) -> Path:
    return config.EVIDENCE / "runs" / batch / run_id


def save(folder: Path, truth: dict) -> None:
    """Copy one run into evidence/: what arrived, what ended inside the process, and what really happened."""
    target = evidence_folder(truth["batch"], truth["run_id"])
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True)
    shutil.copy(folder / "envelopes.jsonl", target / "envelopes.jsonl")
    with (target / "ended.jsonl").open("w") as out:
        for attempt in (1, 2):
            path = folder / f"ended-{attempt}.jsonl"
            if path.exists():
                out.write(path.read_text())
    (target / "truth.json").write_text(json.dumps(truth, indent=1) + "\n")


def summary(truth: dict) -> str:
    parts = [truth["run_id"]]
    for a in truth["attempts"]:
        requests = [e for e in a["events"] if e["kind"] == "request"]
        tools = [e["name"] for e in a["events"] if e["kind"] == "tool"]
        times = " ".join(f"{e['s']:.1f}" for e in requests)
        rows = a["after"]
        parts.append(
            f"#{a['attempt']} exit {a['exit']} | chat s {times} | {', '.join(tools)} | "
            f"ledger {[p['amount_cents'] / 100 for p in rows['ledger']]} receipts {len(rows['outbox'])}"
        )
    refused = [f["status"] for f in truth["forwarded"] or [] if f["status"] != 200]
    if refused:
        parts.append(f"NOT ACCEPTED BY SENTRY: {refused}")
    return "\n   ".join(parts)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--clean", type=int, metavar="N", help="N runs without a kill")
    parser.add_argument("--kill", choices=[*KILL_POINTS, *PROBES])
    parser.add_argument("--signal", choices=["SIGKILL", "SIGTERM"], default="SIGKILL")
    parser.add_argument("--arm", choices=list(ARMS), default="A")
    parser.add_argument("--model", choices=list(config.MODELS), default=config.MAIN_MODEL)
    parser.add_argument("--batch", default=SCRATCH, help="folder under evidence/runs/")
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--first", type=int, default=1, help="number of the first run")
    parser.add_argument(
        "--refuse", action="store_true", help="probe: no server listens during the first attempt"
    )
    parser.add_argument("--forward", action="store_true", help="also send every envelope to the real DSN")
    options = parser.parse_args()
    if bool(options.clean) == bool(options.kill):
        parser.error("choose either --clean N or --kill K1..K5")
    if options.kill in PROBES and options.arm != "C":
        parser.error("the probes are about arm C")
    upstream = config.sentry_dsn() if options.forward else None
    if options.forward and not upstream:
        parser.error("--forward needs SENTRY_DSN")

    cell = (
        "clean" if options.clean else f"{options.kill}-{options.signal}{'-refused' if options.refuse else ''}"
    )
    with Recorder(upstream) as recorder:
        for number in range(options.first, options.first + (options.clean or options.runs)):
            print(
                summary(one_run(recorder, f"{options.batch}-{options.arm}-{cell}-{number}", options)),
                flush=True,
            )


if __name__ == "__main__":
    main()
