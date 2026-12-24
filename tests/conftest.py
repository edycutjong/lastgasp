"""The tests use the real SDK, a real worker process and real kills. Only the model is scripted.

Nothing here feeds the published numbers: every run in evidence/ used a real model.
"""

import argparse
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from lastgasp import config, run

API_KEY = "test-key-1234567890"
SCRIPT = [
    ("lookup_order", {"order_id": "A17"}),
    ("issue_refund", {"order_id": "A17", "amount": 18, "reason": "broken mug"}),
    ("send_receipt", {"order_id": "A17", "amount": 18}),
]


class ScriptedModel(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        time.sleep(self.server.delay_s)
        done = sum(m["role"] == "tool" for m in body["messages"])
        if self.server.fail_at == done:
            # the shape of a provider error that names the account
            self.reply(
                429, {"error": {"message": "slow down", "user_id": "user_abc", "mail": "owner@example.com"}}
            )
            return
        message = {"role": "assistant", "content": "Refunded."}
        if done < len(self.server.script):
            name, arguments = self.server.script[done]
            function = {"name": name, "arguments": json.dumps(arguments)}
            message = {"role": "assistant", "content": None}
            message["tool_calls"] = [{"id": f"call_{done}", "type": "function", "function": function}]
        choice = {"index": 0, "finish_reason": "stop", "message": message}
        usage = {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}
        reply = {"id": "r", "object": "chat.completion", "created": 0, "model": body["model"]}
        self.reply(200, {**reply, "choices": [choice], "usage": usage})

    def reply(self, status, payload):
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_args):
        pass


@pytest.fixture
def scripted(tmp_path, monkeypatch):
    server = ThreadingHTTPServer(("127.0.0.1", 0), ScriptedModel)
    server.daemon_threads = True
    server.fail_at = None
    server.delay_s = 0
    server.script = SCRIPT
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("LASTGASP_TEST_BASE_URL", f"http://127.0.0.1:{server.server_port}/v1")
    monkeypatch.setenv(config.MODELS[config.MAIN_MODEL].key_env, API_KEY)
    monkeypatch.setattr(config, "DATA", tmp_path / "data")
    monkeypatch.setattr(config, "EVIDENCE", tmp_path / "evidence")
    monkeypatch.setattr(run, "SETTLE_S", 0.1)
    yield server
    server.shutdown()


@pytest.fixture
def options():
    def make(**changes):
        values = {"batch": "test", "arm": "A", "kill": None, "signal": "SIGKILL", "model": config.MAIN_MODEL}
        return argparse.Namespace(**{**values, **changes})

    return make
