"""The fix on its own, small enough to copy. `python announce.py` with SENTRY_DSN set sends one announced step."""

import signal
import sys

import sentry_sdk

signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))  # let open spans end and be sent


def announced(tool, arguments, key, run):
    note = {"sentry.op": "myagent.intent", "myagent.key": key}
    with sentry_sdk.start_span(name=f"intent {tool}", attributes=note):
        pass  # it has ended, so it can be sent
    sentry_sdk.flush(timeout=2.0)  # wait until it has left the process, at most 2 s
    return run(**arguments, key=key)  # now do it, with a key that cannot pay twice


if __name__ == "__main__":
    sentry_sdk.init(traces_sample_rate=1.0, server_name="my-agent")
    announced(
        "issue_refund", {"order_id": "A17", "amount": 18}, "T-1:A17", lambda **call: print("refund", call)
    )
