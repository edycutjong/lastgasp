"""Read back from Sentry what it received. Reading only: every request here is a GET.

The token comes from SENTRY_AUTH_TOKEN (or the same line in ~/.config/sentry/sentry.env) and needs the scopes
org:read, project:read and event:read. The organisation and the project are taken from the DSN. The organisation's
name is written to no file under evidence/; the short ids in issues.csv begin with the project's.
"""

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from . import config

ENV_FILE = Path.home() / ".config" / "sentry" / "sentry.env"
RETRIES = 5


class SentryError(Exception):
    """The API refused a request. The message holds the status and Sentry's own words, never the token."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def token() -> str | None:
    if value := os.environ.get("SENTRY_AUTH_TOKEN"):
        return value
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text().splitlines():
            name, _, value = line.partition("=")
            if name.strip() == "SENTRY_AUTH_TOKEN" and value.strip():
                return value.strip().strip("\"'")
    return None


def where(dsn: str) -> tuple[str, str, str]:
    """(API address, organisation id, project id) for a sentry.io DSN such as https://k@o1.ingest.us.sentry.io/2."""
    parts = urlsplit(dsn)
    host = parts.hostname or ""
    found = re.fullmatch(r"o(\d+)\.ingest\.(?:([a-z]+)\.)?sentry\.io", host)
    if not found:
        raise SentryError("the DSN is not a sentry.io DSN, so there is no API to read it back from")
    organisation, region = found.groups()
    base = f"https://{region}.sentry.io" if region else "https://sentry.io"
    return f"{base}/api/0", organisation, parts.path.rpartition("/")[2]


class Api:
    def __init__(self, dsn: str | None = None, auth: str | None = None):
        dsn, auth = dsn or config.sentry_dsn(), auth or token()
        if not dsn or not auth:
            raise SystemExit("reading Sentry back needs SENTRY_DSN and SENTRY_AUTH_TOKEN")
        self.base, self.organisation, self.project = where(dsn)
        self._auth = auth

    def get(self, path: str, params: list[tuple[str, str]] | None = None) -> tuple[object, str | None]:
        """One GET. Returns the decoded body and the cursor of the next page, if there is one."""
        url = f"{self.base}{path}" + (f"?{urllib.parse.urlencode(params)}" if params else "")
        request = urllib.request.Request(url, headers={"Authorization": f"Bearer {self._auth}"})
        for attempt in range(RETRIES):
            try:
                with urllib.request.urlopen(request, timeout=30) as response:
                    return json.load(response), next_cursor(response.headers.get("Link", ""))
            except urllib.error.HTTPError as error:
                if error.code == 429 and attempt < RETRIES - 1:
                    reset = float(error.headers.get("X-Sentry-Rate-Limit-Reset") or 0)
                    time.sleep(min(60.0, max(2.0, reset - time.time())))
                    continue
                detail = error.read(300).decode("utf-8", "replace")
                raise SentryError(f"HTTP {error.code} for {path}: {detail}", error.code) from None
            except OSError as error:  # no connection, or no answer in time
                if attempt == RETRIES - 1:
                    raise SentryError(f"{type(error).__name__} for {path}") from None
                time.sleep(2.0**attempt)
        raise SentryError(f"no answer for {path}")

    def spans(self, trace_ids: list[str], fields: list[str]) -> list[dict]:
        """Every span Sentry holds for these traces."""
        query = [("dataset", "spans"), ("statsPeriod", "14d"), ("per_page", "100"), ("project", self.project)]
        query += [("query", f"trace:[{','.join(trace_ids)}]"), ("sampling", "HIGHEST_ACCURACY")]
        query += [("field", field) for field in fields]
        if "timestamp" in fields:
            query += [("sort", "timestamp")]  # without an order, rows can move between pages
        rows, cursor = [], None
        while True:
            page = query + ([("cursor", cursor)] if cursor else [])
            body, cursor = self.get(f"/organizations/{self.organisation}/events/", page)
            rows += body["data"]
            if not cursor:
                return rows


def next_cursor(link: str) -> str | None:
    """Sentry pages with a Link header; the `next` entry says whether it holds anything."""
    for entry in link.split(","):
        if 'rel="next"' in entry and 'results="true"' in entry:
            found = re.search(r'cursor="([^"]+)"', entry)
            return found.group(1) if found else None
    return None
