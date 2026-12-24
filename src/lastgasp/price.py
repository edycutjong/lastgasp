"""What one flush costs: the intent span and the flush the agent does before a refund, timed on their own.

python -m lastgasp.price            writes evidence/price.csv; no model is called
python -m lastgasp.price --sentry   the same flush sent straight to the project in SENTRY_DSN, added to that file

`flush()` returns the same way whether Sentry took the span or refused it, so with SENTRY_AUTH_TOKEN the command also
counts how many of those spans Sentry's API returns.

answering   the recorder on this machine answers (a network adds its round trip to this)
refused     nothing listens on the port
silent      the connection opens and nobody ever answers
sentry      Sentry itself, over this machine's network, without the recorder (environment `price-probe`)
"""

import csv
import json
import os
import sys
import tempfile
import time
from importlib.metadata import version
from pathlib import Path

import sentry_sdk

from . import config, tracing
from .recorder import Recorder
from .run import unused_port
from .sentry_api import Api, token

TIMES = {"answering": 50, "refused": 50, "silent": 5, "sentry": 40}
COLUMNS = ["mode", "n", "flush_ms", "sentry_sdk", "in_sentry"]
COUNT_READS = 16
COUNT_EVERY_S = 30


def measure(mode: str, dsn: str, log: Path) -> list[dict]:
    tracing.init(dsn, log)
    rows = []
    for number in range(1, TIMES[mode] + 1):
        tracing.intent("issue_refund", {"order_id": config.ORDER_ID, "amount": 18}, "T-1:A17")
        rows.append({"mode": mode, "n": number, "flush_ms": round(tracing.flush(), 2)})
    sentry_sdk.get_client().close(timeout=0)
    return rows


def local(folder: Path) -> list[dict]:
    """The three servers this machine can play."""
    with Recorder() as recorder:
        recorder.output = folder / "envelopes.jsonl"
        log = folder / "ended.jsonl"
        rows = measure("answering", recorder.dsn, log)
        rows += measure("refused", f"http://lastgasp@127.0.0.1:{unused_port()}/1", log)
        recorder.answering.clear()
        return rows + measure("silent", recorder.dsn, log)


def straight_to_sentry(folder: Path) -> list[dict]:
    dsn = config.sentry_dsn()
    if not dsn:
        raise SystemExit("--sentry needs SENTRY_DSN")
    os.environ["SENTRY_ENVIRONMENT"] = "price-probe"  # keeps these spans apart from the runs
    log = folder / "ended.jsonl"
    rows = measure("sentry", dsn, log)
    arrived = count_in_sentry(Api(dsn), log) if token() else ""
    return [{**row, "in_sentry": arrived} for row in rows]


def count_in_sentry(api: Api, log: Path) -> int:
    """How many of the timed spans Sentry returns, once all are there or the wait is over."""
    spans = [json.loads(line) for line in log.read_text().splitlines()]
    mine = {span["span_id"] for span in spans}
    traces = sorted({span["trace_id"] for span in spans})
    found: set = set()
    for _ in range(COUNT_READS):
        time.sleep(COUNT_EVERY_S)
        for start in range(0, len(traces), 20):
            rows = api.spans(traces[start : start + 20], ["id", "timestamp"])
            found |= {row["id"].replace("-", "") for row in rows} & mine
        print(f"Sentry returns {len(found)} of {len(mine)} timed spans", flush=True)
        if found == mine:
            break
    return len(found)


def main() -> int:
    path = config.EVIDENCE / "price.csv"
    saved = list(csv.DictReader(path.open())) if path.exists() else []
    with tempfile.TemporaryDirectory() as folder:
        if "--sentry" in sys.argv:
            rows = straight_to_sentry(Path(folder))
            kept = [row for row in saved if row["mode"] != "sentry"]
        else:
            rows = local(Path(folder))
            kept = [row for row in saved if row["mode"] == "sentry"]
    for row in rows:
        row["sentry_sdk"] = version("sentry-sdk")
    with path.open("w", newline="") as out:
        writer = csv.DictWriter(out, fieldnames=COLUMNS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(kept + rows)
    return 0


if __name__ == "__main__":
    sys.exit(main())
