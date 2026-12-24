"""The three tools. `issue_refund` pays first and updates the order row second, like most real refund code.

A kill between those two writes leaves money moved and nothing on the order that says so.
"""

import json
import time
from collections.abc import Callable

from .store import Store


class ToolError(Exception):
    """A refusal the model is told about."""


def _tool(name: str, description: str, properties: dict) -> dict:
    parameters = {"type": "object", "properties": properties, "required": list(properties)}
    return {
        "type": "function",
        "function": {"name": name, "description": description, "parameters": parameters},
    }


_STRING, _NUMBER = {"type": "string"}, {"type": "number"}
TOOLS = [
    _tool("lookup_order", "Read an order from the shop database", {"order_id": _STRING}),
    _tool(
        "issue_refund",
        "Refund part or all of an order",
        {"order_id": _STRING, "amount": _NUMBER, "reason": _STRING},
    ),
    _tool("send_receipt", "Email the customer a refund receipt", {"order_id": _STRING, "amount": _NUMBER}),
]
DESCRIPTIONS = {t["function"]["name"]: t["function"]["description"] for t in TOOLS}


class Toolbox:
    """`checkpoint(name)` is where the harness may kill the process.

    `ticket_id` switches the idempotency key on (arm C): one refund and one receipt per ticket and order.
    """

    def __init__(self, store: Store, checkpoint: Callable[[str], None], ticket_id: str | None = None):
        self.store = store
        self.checkpoint = checkpoint
        self.ticket_id = ticket_id

    def key(self, order_id: str) -> str | None:
        return f"{self.ticket_id}:{order_id}" if self.ticket_id else None

    def call(self, name: str, arguments: dict) -> dict:
        if name not in DESCRIPTIONS:
            raise ToolError(f"unknown tool {name}")
        try:
            return getattr(self, name)(**arguments)
        except (TypeError, ValueError) as error:
            raise ToolError(f"bad arguments: {error}") from error

    def _order(self, order_id: str) -> dict:
        order = self.store.order(order_id)
        if order is None:
            raise ToolError(f"no order {order_id}")
        return order

    def lookup_order(self, order_id: str) -> dict:
        order = self._order(order_id)
        refunds = [
            {"refund_id": r["refund_id"], "amount": r["amount"], "reason": r["reason"], "at": _ago(r["at"])}
            for r in json.loads(order["refunds"])
        ]
        return {
            "order_id": order["id"],
            "items": json.loads(order["items"]),
            "total": order["total_cents"] / 100,
            "status": order["status"],
            "refunds": refunds,
        }

    def issue_refund(self, order_id: str, amount: float, reason: str) -> dict:
        order = self._order(order_id)
        cents = round(float(amount) * 100)
        noted = sum(round(r["amount"] * 100) for r in json.loads(order["refunds"]))
        if not 0 < cents <= order["total_cents"] - noted:
            raise ToolError(f"amount must be between 0 and {(order['total_cents'] - noted) / 100:.2f}")
        key = self.key(order_id)
        if not self.store.pay(order_id, cents, str(reason), key):
            earlier = self.store.payment_for(key)
            return {**_short(earlier), "note": "already refunded for this ticket, no money moved"}
        self.checkpoint("K2")
        payment = self.store.last_payment(order_id)
        self.store.note_refund_on_order(order_id, {**payment, "at": time.time()})
        return {"ok": True, "refund_id": payment["refund_id"]}

    def send_receipt(self, order_id: str, amount: float) -> dict:
        self._order(order_id)
        if not self.store.write_receipt(order_id, round(float(amount) * 100), self.key(order_id)):
            return {"ok": True, "note": "a receipt for this ticket was already sent, nothing sent"}
        self.checkpoint("K4")
        return {"ok": True}

    def did_money_move(self, order_id: str) -> dict:
        """After a restart: ask the ledger, and write a refund the last process did not live to note on the order."""
        payment = self.store.payment_for(self.key(order_id))
        noted = {r["refund_id"] for r in json.loads(self._order(order_id)["refunds"])}
        repaired = payment is not None and payment["refund_id"] not in noted
        if repaired:
            self.store.note_refund_on_order(order_id, payment)
        return {"payment": payment, "order_repaired": repaired}


def _short(payment: dict) -> dict:
    return {"ok": True, "refund_id": payment["refund_id"], "amount": payment["amount"]}


def _ago(at: float) -> str:
    return f"{max(0, round(time.time() - at))} seconds ago"
