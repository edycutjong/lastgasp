"""The Sentry project's issues, by title and event count. Reading only.

    python -m lastgasp.issues

Writes evidence/issues.csv, resolved issues included. No link is kept: it would name the Sentry organisation.
"""

import sys

from .report import write_csv
from .sentry_api import Api


def row_of(issue: dict) -> dict:
    return {
        "short_id": issue["shortId"],
        "category": issue.get("issueCategory", ""),
        "level": issue.get("level", ""),
        "title": issue["title"].split(" - ")[0],  # what follows is the provider's whole error body
        "events": int(issue["count"]),
        "status": issue["status"],
        "first_seen": issue["firstSeen"],
        "last_seen": issue["lastSeen"],
    }


def every_issue(api: Api) -> list[dict]:
    found, cursor = [], None
    while True:
        # An empty query: without it Sentry lists unresolved issues only.
        params = [("query", ""), ("statsPeriod", "")] + ([("cursor", cursor)] if cursor else [])
        body, cursor = api.get(f"/projects/{api.organisation}/{api.project}/issues/", params)
        found += body
        if not cursor:
            return found


def main() -> int:
    rows = sorted((row_of(issue) for issue in every_issue(Api())), key=lambda r: r["first_seen"])
    if not rows:
        sys.exit("the project has no issues")
    write_csv("issues.csv", rows)
    for row in rows:
        print(f"{row['short_id']}  {row['events']} events  {row['status']}  {row['title']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
