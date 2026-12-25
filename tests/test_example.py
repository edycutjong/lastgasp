"""The snippet in the post, run as it is printed there: kill it inside the side effect and see what got out."""

import os
import signal
import subprocess
import sys

import pytest

from lastgasp import config
from lastgasp.recorder import Recorder, read_spans

WORKER = """
import os, signal, sentry_sdk
from announce import announced
sentry_sdk.init(traces_sample_rate=1.0, server_name="test-worker")
def pay(order_id, amount, key):
    os.kill(os.getpid(), signal.{signal})
with sentry_sdk.start_span(name="run"):
    announced("issue_refund", {{"order_id": "A17", "amount": 18}}, "T-1:A17", pay)
"""


@pytest.mark.parametrize(
    ("name", "code", "arrived"),
    [("SIGKILL", -signal.SIGKILL, ["intent issue_refund"]), ("SIGTERM", 143, ["intent issue_refund", "run"])],
)
def test_the_note_gets_out_when_the_step_kills_the_process(tmp_path, name, code, arrived):
    with Recorder() as recorder:
        recorder.output = tmp_path / "envelopes.jsonl"
        env = {**os.environ, "SENTRY_DSN": recorder.dsn, "PYTHONPATH": str(config.ROOT / "examples")}
        done = subprocess.run(
            [sys.executable, "-c", WORKER.format(signal=name)], check=False, env=env, timeout=30
        )
    assert done.returncode == code
    assert [span["name"] for span in read_spans(tmp_path / "envelopes.jsonl")] == arrived
