"""Does a Sentry Cron check-in report a run that died? A probe on its own, never part of the grid.

python -m lastgasp.cron restart    killed inside the refund, and the ticket is delivered again at once
python -m lastgasp.cron dead       killed inside the refund, and nobody starts it again
python -m lastgasp.cron ok         nobody kills it
python -m lastgasp.cron read       only read Sentry again for the saved probes and rewrite evidence/cron.csv

Run them in that order, `restart`, `dead`, `ok`: a later `ok` check-in stops an earlier timed-out one from raising an
issue. Sentry counts the runtime limit from the start of the minute, so each probe waits for second 2 of a minute.

Every run is arm A with a real model, forwarded to Sentry. With SENTRY_AUTH_TOKEN the command then waits and reads
the check-ins and the monitor's issue back. Without it, look in Sentry under Crons, monitor `lastgasp-run`.
"""

import argparse
import csv
import itertools
import json
import sys
import time

from . import compare, config
from .cron_worker import SLUG
from .recorder import Recorder, read_items
from .report import write_csv
from .run import evidence_folder, one_run, summary
from .sentry_api import Api, SentryError, token

BATCH = "cron"
CASES = ("restart", "dead", "ok")
WAIT_S = 240  # the runtime limit is 1 minute; Sentry looks for overdue check-ins once a minute
POLL_S = 20
START_SECOND = 2


def check_ins(run_id: str) -> list[dict]:
    """The check-ins that left the processes of one run, in the order they were received."""
    path = evidence_folder(BATCH, run_id) / "envelopes.jsonl"
    return [
        payload
        for line in path.read_text().splitlines()
        for header, payload in read_items(json.loads(line)["envelope"])
        if header["type"] == "check_in"
    ]


def utc(seconds: float | None) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(seconds)) if seconds else ""


def monitor_issues(api: Api) -> list[dict]:
    path = f"/organizations/{api.organisation}/issues/"
    query = [("query", f"monitor.slug:{SLUG}"), ("project", api.project), ("statsPeriod", "14d")]
    return api.get(path, query)[0]


def in_sentry(api: Api) -> dict[str, dict]:
    """Check-ins of the monitor, by id without dashes."""
    body, _ = api.get(f"/organizations/{api.organisation}/monitors/{SLUG}/checkins/")
    return {entry["id"].replace("-", ""): entry for entry in body}


def issue_events(issues: list[dict]) -> int:
    return sum(int(i["count"]) for i in issues)


def row(run_id: str, api: Api | None, events_before: int | None) -> dict:
    truth = compare.load(evidence_folder(BATCH, run_id))["truth"]
    first = truth["attempts"][0]
    killed_at = next((e["t"] for e in first["events"] if e["kind"] == "kill"), None)
    sent = check_ins(run_id)
    case = run_id.split("-")[1]
    found = {
        "run_id": run_id,
        "case": case,
        "outcome": compare.outcome(truth),
        "started_utc": utc(first["started"]),
        "killed_utc": utc(killed_at),
        "check_ins_left": " ".join(c["status"] for c in sent),
        "check_ins_in_sentry": "",
        "issue_events_before": "" if events_before is None else events_before,
        "issue_events_after": "",
        "s_kill_to_seen": "",
        "sentry_sdk": truth["sentry_sdk"],
    }
    if not api:
        return found
    shown = in_sentry(api)
    found["check_ins_in_sentry"] = " ".join(
        shown.get(c["check_in_id"].replace("-", ""), {}).get("status", "absent")
        for c in sent
        if c["status"] == "in_progress"
    )
    issues = monitor_issues(api)
    found["issue_events_after"] = issue_events(issues)
    return found


def next_name(case: str) -> str:
    return next(
        name
        for number in itertools.count(1)
        if not evidence_folder(BATCH, name := f"{BATCH}-{case}-{number}").exists()
    )


def old_rows() -> dict[str, dict]:
    path = config.EVIDENCE / "cron.csv"
    return {r["run_id"]: r for r in csv.DictReader(path.open())} if path.exists() else {}


def wait_for_sentry(api: Api, run_id: str, before: int, found: dict) -> dict:
    """Poll until there is an answer, or until the wait is over.

    A clean run is answered when its check-in is closed, a dead one when a poll sees a new issue event. A restart
    that succeeded may or may not still lead to an issue, so that case is watched for the whole wait.
    """
    end = time.time() + WAIT_S
    killed_at = next(
        (
            e["t"]
            for e in compare.load(evidence_folder(BATCH, run_id))["truth"]["attempts"][0]["events"]
            if e["kind"] == "kill"
        ),
        None,
    )
    seen_after = ""
    while True:
        time.sleep(POLL_S)
        try:
            found = row(run_id, api, before)
        except SentryError as error:
            print(f"could not read Sentry, trying again: {error}")
        else:
            states = found["check_ins_in_sentry"].split()
            events = found["issue_events_after"]
            print(time.strftime("%H:%M:%S"), "check-ins:", states, "issue events:", events)
            if killed_at and seen_after == "" and events != "" and events > before:
                seen_after = round(time.time() - killed_at)
            found["s_kill_to_seen"] = seen_after
            closed = bool(states) and not {"in_progress", "absent"} & set(states)
            if {"ok": closed, "dead": seen_after != "", "restart": False}[found["case"]]:
                return found
        if time.time() > end:
            return found


def events_so_far(api: Api) -> int:
    """Issue events the monitor already has. Before its first check-in there is no monitor, and so none."""
    try:
        return issue_events(monitor_issues(api))
    except SentryError as error:
        if error.status == 404:
            return 0
        raise  # a wrong token should stop the probe before it spends a model run


def wait_for_start() -> None:
    time.sleep((START_SECOND - time.time()) % 60)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=[*CASES, "read"])
    options = parser.parse_args()
    api = Api() if token() else None
    rows = old_rows()
    if options.case != "read":
        upstream = config.sentry_dsn()
        if not upstream:
            parser.error("the probe needs SENTRY_DSN")
        run_id = next_name(options.case)
        kill = None if options.case == "ok" else "K2"
        cell = {"batch": BATCH, "arm": "A", "kill": kill, "signal": "SIGKILL", "model": config.MAIN_MODEL}
        cell |= {"worker": "lastgasp.cron_worker", "redeliver": options.case == "restart"}
        before = events_so_far(api) if api else None
        with Recorder(upstream) as recorder:
            wait_for_start()
            truth = one_run(recorder, run_id, argparse.Namespace(**cell))
        print(summary(truth))
        print("check-ins that left:", " ".join(c["status"] for c in check_ins(run_id)))
        rows[run_id] = row(run_id, None, before)
        write_csv("cron.csv", list(rows.values()))  # the run is on record whatever Sentry answers next
        if api:
            rows[run_id] = wait_for_sentry(api, run_id, before, rows[run_id])
    elif api:
        for folder in compare.runs(BATCH):
            fresh = row(folder.name, api, None)
            # the issue count right after the run is the measurement and is kept; the check-in states are read again
            rows.setdefault(folder.name, fresh)["check_ins_in_sentry"] = fresh["check_ins_in_sentry"]
    write_csv("cron.csv", list(rows.values()))
    for found in rows.values():
        print(dict(found))
    return 0


if __name__ == "__main__":
    sys.exit(main())
