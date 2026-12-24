"""What one flush costs: the intent span and the flush the agent does before a refund, timed on their own.

python -m lastgasp.price      writes evidence/price.csv; no model is called

answering   the recorder on this machine answers (a network adds its round trip to this)
refused     nothing listens on the port
silent      the connection opens and nobody ever answers
"""

import csv
import socket
import sys
import tempfile
from importlib.metadata import version
from pathlib import Path

import sentry_sdk

from . import config, tracing
from .recorder import Recorder

TIMES = {"answering": 50, "refused": 50, "silent": 5}


def unused_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def measure(mode: str, dsn: str, log: Path) -> list[dict]:
    tracing.init(dsn, log)
    rows = []
    for number in range(1, TIMES[mode] + 1):
        tracing.intent("issue_refund", {"order_id": config.ORDER_ID, "amount": 18}, "T-1:A17")
        rows.append({"mode": mode, "n": number, "flush_ms": round(tracing.flush(), 2)})
    sentry_sdk.get_client().close(timeout=0)
    return rows


def main() -> int:
    rows = []
    with tempfile.TemporaryDirectory() as folder, Recorder() as recorder:
        recorder.output = Path(folder) / "envelopes.jsonl"
        log = Path(folder) / "ended.jsonl"
        rows += measure("answering", recorder.dsn, log)
        rows += measure("refused", f"http://lastgasp@127.0.0.1:{unused_port()}/1", log)
        recorder.answering.clear()
        rows += measure("silent", recorder.dsn, log)
    for row in rows:
        row["sentry_sdk"] = version("sentry-sdk")
    with (config.EVIDENCE / "price.csv").open("w", newline="") as out:
        writer = csv.DictWriter(out, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    return 0


if __name__ == "__main__":
    sys.exit(main())
