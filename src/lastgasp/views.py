"""How Sentry's Conversations page lists the runs that were killed. Reading only: every request is a GET.

python -m lastgasp.views published     writes evidence/conversations.csv

One row for each saved run in which a kill landed: the conversation the dead process belongs to, as Sentry's own
list reports it. The endpoint is the one behind Explore > Agents > Conversations. It is not part of Sentry's
documented API, so it may change. The organisation name and the conversation links are not saved.
"""

import sys

from . import compare
from .report import write_csv
from .sentry_api import Api

INTENT_OP = "lastgasp.intent"


def listed(api: Api) -> dict[str, dict]:
    """Every conversation of the project in the last 14 days, by conversation id."""
    query = [("project", api.project), ("statsPeriod", "14d"), ("per_page", "100")]
    found: dict[str, dict] = {}
    cursor = None
    while True:
        page = query + ([("cursor", cursor)] if cursor else [])
        body, cursor = api.get(f"/organizations/{api.organisation}/ai-conversations/", page)
        rows = body if isinstance(body, list) else body["data"]
        found |= {row["conversationId"]: row for row in rows}
        if not cursor:
            return found


def intents_shown(api: Api, conversation: str) -> int:
    """How many of our intent spans one conversation's page is given."""
    path = f"/organizations/{api.organisation}/ai-conversations/{conversation}/"
    body, _ = api.get(path, [("project", api.project), ("statsPeriod", "14d")])
    return sum(span.get("span.op") == INTENT_OP for span in body["spans"])


def conversation_of(spans: list[dict]) -> str | None:
    """The conversation id of the AI spans. Every span carries the id, and only `gen_ai.*` ones make a conversation."""
    ids = (
        s["attributes"].get("gen_ai.conversation.id")
        for s in spans
        if str(s["attributes"].get("sentry.op")).startswith("gen_ai.")
    )
    return next((i for i in ids if i), None)


def view_of(run: dict, conversations: dict[str, dict], api: Api) -> dict:
    truth = run["truth"]
    dead = compare.of_attempt(run["arrived"], 1)
    conversation = conversation_of(dead)
    entry = conversations.get(conversation) if conversation else None
    restart = conversation_of(compare.of_attempt(run["arrived"], 2))
    sent_intents = sum(s["attributes"].get("sentry.op") == INTENT_OP for s in dead)
    return {
        "batch": truth["batch"],
        "run_id": truth["run_id"],
        "arm": truth["arm"],
        "kill": truth["kill"],
        "signal": truth["signal"],
        "dead_run_sent_ai_span": conversation is not None,
        "listed": entry is not None,
        "shares_restarts_conversation": conversation is not None and conversation == restart,
        "llm_calls": entry["llmCalls"] if entry else "",
        "tool_calls": entry["toolCalls"] if entry else "",
        "errors": entry["errors"] if entry else "",
        "agent_named": bool(entry["flow"]) if entry else "",
        "intents_sent": sent_intents,
        "intents_on_page": intents_shown(api, conversation) if entry and sent_intents else "",
    }


def main() -> int:
    batches = sys.argv[1:] or ["published", "held-out-forwarded"]
    runs = [compare.load(folder) for batch in batches for folder in compare.runs(batch)]
    runs = [r for r in runs if r["truth"]["forwarded"] and r["truth"]["kill"]]
    runs = [r for r in runs if compare.outcome(r["truth"]) == "ok"]
    if not runs:
        sys.exit(f"no forwarded killed runs in {', '.join(batches)}")
    api = Api()
    conversations = listed(api)
    rows = [view_of(run, conversations, api) for run in runs]
    write_csv("conversations.csv", rows)
    print(f"{len(rows)} killed runs, {sum(r['listed'] for r in rows)} listed as a conversation")
    return 0


if __name__ == "__main__":
    sys.exit(main())
