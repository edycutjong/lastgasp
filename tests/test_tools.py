import json

import pytest

from lastgasp.compare import evidence_of
from lastgasp.store import Store
from lastgasp.tools import Toolbox, ToolError


@pytest.fixture
def store(tmp_path):
    return Store.create(tmp_path / "shop")


def test_money_moves_before_the_order_row_knows(store):
    seen = {}
    tools = Toolbox(store, lambda point: seen.update({point: store.snapshot()}))
    tools.issue_refund("A17", 18, "broken")
    assert [p["amount_cents"] for p in seen["K2"]["ledger"]] == [1800]
    assert seen["K2"]["order_refunds"] == []
    assert tools.lookup_order("A17")["refunds"][0]["amount"] == 18


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("issue_refund", {"order_id": "A17", "amount": 40, "reason": "x"}),
        ("issue_refund", {"order_id": "A17", "amount": -1, "reason": "x"}),
        ("issue_refund", {"order_id": "A17"}),
        ("lookup_order", {"order_id": "B1"}),
        ("drop_tables", {}),
    ],
)
def test_bad_calls_are_refused_and_move_no_money(store, name, arguments):
    with pytest.raises(ToolError):
        Toolbox(store, lambda _point: None).call(name, arguments)
    assert store.snapshot()["ledger"] == []


def span(op, tool=None, name="", **extra):
    attributes = {"sentry.op": op, **extra}
    if tool:
        attributes["gen_ai.tool.name"] = tool
    return {"name": name, "attributes": attributes}


def test_how_a_trace_can_show_a_refund():
    paid = span(
        "gen_ai.execute_tool", "issue_refund", **{"gen_ai.tool.call.result": json.dumps({"ok": True})}
    )
    refused = span(
        "gen_ai.execute_tool", "issue_refund", **{"gen_ai.tool.call.result": json.dumps({"ok": False})}
    )
    cut_short = span("gen_ai.execute_tool", "issue_refund")
    intent = span("lastgasp.intent", name="intent issue_refund")
    assert evidence_of([intent, paid], "issue_refund") == "result"
    assert evidence_of([intent, cut_short], "issue_refund") == "interrupted"
    assert evidence_of([intent], "issue_refund") == "intent only"
    assert evidence_of([refused], "issue_refund") == "neither"
    assert evidence_of([], "issue_refund") == "neither"


def test_key_returns_the_first_refund_and_moves_nothing(tmp_path):
    store = Store.create(tmp_path / "shop")
    toolbox = Toolbox(store, lambda _point: None, ticket_id="T-1")
    first = toolbox.issue_refund("A17", 18, "broken")
    again = toolbox.issue_refund("A17", 10, "broken")
    assert (again["refund_id"], again["amount"]) == (
        first["refund_id"],
        18.0,
    )  # the real amount, not the new one
    assert "no money moved" in again["note"]
    toolbox.send_receipt("A17", 18)
    assert "nothing sent" in toolbox.send_receipt("A17", 18)["note"]
    after = store.snapshot()
    assert [len(after[k]) for k in ("ledger", "outbox", "order_refunds")] == [1, 1, 1]
