"""A small HTTP server that the SDK believes is Sentry. It lives outside the process that gets killed.

It saves every envelope it receives. With a real DSN it also passes each one on to Sentry. The worker only ever
knows a placeholder key, so the real one cannot end up in a file or in the `baggage` header the SDK adds to model
requests; the recorder swaps it into the envelope header and leaves the items as they are, byte for byte.
What it holds is "what left the process". It is not a picture of what Sentry shows.
"""

import gzip
import json
import queue
import re
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Self
from urllib.parse import urlsplit

PLACEHOLDER_KEY = "lastgasp"


class Recorder:
    def __init__(self, upstream_dsn: str | None = None):
        self.output: Path | None = None
        self.answering = threading.Event()  # cleared: connections open, nothing is read, saved or answered
        self.answering.set()
        self.upstream = urlsplit(upstream_dsn) if upstream_dsn else None
        self._forwarded: list[dict] = []
        self._queue: queue.Queue = queue.Queue()
        self._lock = threading.Lock()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.server.daemon_threads = True

    @property
    def dsn(self) -> str:
        return f"http://{PLACEHOLDER_KEY}@127.0.0.1:{self.server.server_port}/1"

    def __enter__(self) -> Self:
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        if self.upstream:
            threading.Thread(target=self._forward_loop, daemon=True).start()
        return self

    def forwarded(self) -> list[dict]:
        """Wait until everything received so far was passed on; return and forget the answers."""
        self._queue.join()
        answers, self._forwarded = self._forwarded, []
        return answers

    def __exit__(self, *_exc) -> None:
        self.answering.set()
        self._queue.join()
        self.server.shutdown()
        self.server.server_close()

    def _handler(recorder):
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                if not recorder.answering.is_set():
                    recorder.answering.wait()
                    self.close_connection = True
                    return
                body = self.rfile.read(int(self.headers.get("content-length", 0)))
                if self.headers.get("content-encoding") == "gzip":
                    body = gzip.decompress(body)
                recorder._save(body)
                if recorder.upstream:
                    recorder._queue.put((body, dict(self.headers)))
                self.send_response(200)
                self.send_header("content-length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *_args):
                pass

        return Handler

    def _save(self, body: bytes) -> None:
        at, text = time.time(), body.decode("utf-8")
        with self._lock:
            if self.output is None:
                raise RuntimeError("envelope received while no run is recorded")
            with self.output.open("a") as out:
                out.write(json.dumps({"received": at, "envelope": text}) + "\n")

    def _forward_loop(self) -> None:
        while True:
            body, headers = self._queue.get()
            started = time.perf_counter()
            try:
                with urllib.request.urlopen(self._for_sentry(body, headers), timeout=20) as response:
                    status = response.status
            except urllib.error.HTTPError as error:
                status = error.code
            except Exception as error:  # noqa: BLE001 - a dead thread would hang the harness
                status = type(error).__name__
            finally:
                self._forwarded.append(
                    {"status": status, "ms": round((time.perf_counter() - started) * 1000)}
                )
                self._queue.task_done()

    def _for_sentry(self, body: bytes, headers: dict) -> urllib.request.Request:
        key, host = self.upstream.username, self.upstream.netloc.rpartition("@")[2]
        prefix, _, project = self.upstream.path.rpartition("/")
        head, newline, items = body.partition(b"\n")
        head = head.replace(f'"public_key":"{PLACEHOLDER_KEY}"'.encode(), f'"public_key":"{key}"'.encode())
        names = {name.lower(): value for name, value in headers.items()}
        return urllib.request.Request(
            f"{self.upstream.scheme}://{host}{prefix}/api/{project}/envelope/",
            data=gzip.compress(head + newline + items),
            headers={
                "Content-Type": names.get("content-type", "application/x-sentry-envelope"),
                "Content-Encoding": "gzip",
                "User-Agent": names.get("user-agent", ""),
                "X-Sentry-Auth": names["x-sentry-auth"].replace(PLACEHOLDER_KEY, key),
            },
            method="POST",
        )


def read_items(envelope: str) -> list[tuple[dict, dict]]:
    """Split one envelope into (item header, JSON payload) pairs."""
    data = envelope.encode("utf-8")
    items, position = [], data.index(b"\n") + 1
    while position < len(data):
        end = data.index(b"\n", position)
        line = data[position:end]
        position = end + 1
        if not line.strip():
            continue
        header = json.loads(line)
        if "length" in header:
            stop = position + header["length"]
        else:
            stop = data.find(b"\n", position)
            stop = len(data) if stop < 0 else stop
        items.append((header, json.loads(data[position:stop])))
        position = stop + 1
    return items


def read_spans(path: Path) -> list[dict]:
    """Every span that arrived, in arrival order (which is the order they ended), with plain attribute values."""
    spans = []
    if path.exists():
        for line in path.read_text().splitlines():
            for header, payload in read_items(json.loads(line)["envelope"]):
                if header["type"] == "span":
                    spans += [_plain(span) for span in payload["items"]]
    return spans


def _plain(span: dict) -> dict:
    attributes = {k: v["value"] if isinstance(v, dict) else v for k, v in span.get("attributes", {}).items()}
    return {**span, "attributes": attributes}


def scan(text: str, secrets: list[str]) -> list[str]:
    """Private strings found in an envelope: given secrets, home paths, email addresses, keys."""
    found = [f"secret #{i}" for i, secret in enumerate(secrets) if secret and secret.lower() in text.lower()]
    found += re.findall(r"/Users/|/home/\w+", text)
    found += re.findall(r"[\w.+-]+@[\w-]+\.\w+", text)
    found += re.findall(r"sk-or-|gsk_|ingest\.\w*\.?sentry\.io", text)
    return found
