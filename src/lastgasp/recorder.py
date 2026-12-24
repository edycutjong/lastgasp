"""A small HTTP server that the SDK believes is Sentry. It lives outside the process that gets killed.

It saves every envelope it receives. With a real DSN it also passes each body on to Sentry, byte for byte.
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

HIDDEN_KEY = "DSN_KEY"


class Recorder:
    def __init__(self, upstream_dsn: str | None = None):
        self.output: Path | None = None
        self.upstream = urlsplit(upstream_dsn) if upstream_dsn else None
        self.key = self.upstream.username if self.upstream else "lastgasp"
        self.project = self.upstream.path.strip("/") if self.upstream else "1"
        self.forwarded: list[dict] = []
        self._queue: queue.Queue = queue.Queue()
        self._lock = threading.Lock()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.server.daemon_threads = True

    @property
    def dsn(self) -> str:
        return f"http://{self.key}@127.0.0.1:{self.server.server_port}/{self.project}"

    def __enter__(self) -> Self:
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        if self.upstream:
            threading.Thread(target=self._forward_loop, daemon=True).start()
        return self

    def __exit__(self, *_exc) -> None:
        self._queue.join()
        self.server.shutdown()
        self.server.server_close()

    def _handler(recorder):
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("content-length", 0)))
                recorder._save(body, self.headers.get("content-encoding"))
                if recorder.upstream:
                    recorder._queue.put((body, dict(self.headers)))
                self.send_response(200)
                self.send_header("content-length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *_args):
                pass

        return Handler

    def _save(self, body: bytes, encoding: str | None) -> None:
        at = time.time()
        text = (gzip.decompress(body) if encoding == "gzip" else body).decode("utf-8")
        if self.upstream:
            text = text.replace(self.key, HIDDEN_KEY)
        with self._lock:
            if self.output is None:
                raise RuntimeError("envelope received while no run is recorded")
            with self.output.open("a") as out:
                out.write(json.dumps({"received": at, "envelope": text}) + "\n")

    def _forward_loop(self) -> None:
        url = (
            f"{self.upstream.scheme}://{self.upstream.netloc.rpartition('@')[2]}/api/{self.project}/envelope/"
        )
        while True:
            body, headers = self._queue.get()
            keep = {
                k: v
                for k, v in headers.items()
                if k.lower().startswith(("content-", "x-sentry", "user-agent"))
            }
            keep = {k: v for k, v in keep.items() if k.lower() != "content-length"}
            started = time.perf_counter()
            try:
                request = urllib.request.Request(url, data=body, headers=keep, method="POST")
                with urllib.request.urlopen(request, timeout=20) as response:
                    status = response.status
            except urllib.error.HTTPError as error:
                status = error.code
            except OSError as error:
                status = type(error).__name__
            self.forwarded.append({"status": status, "ms": round((time.perf_counter() - started) * 1000)})
            self._queue.task_done()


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
    """Private strings found in an envelope: given secrets, home paths, email addresses."""
    found = [f"secret #{i}" for i, secret in enumerate(secrets) if secret and secret.lower() in text.lower()]
    found += re.findall(r"/Users/|/home/\w+", text)
    found += re.findall(r"[\w.+-]+@[\w-]+\.\w+", text)
    return found
