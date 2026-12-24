"""Two SQLite files: the shop's own records, and the payment ledger that says where the money went.

The ledger stands in for a payment provider. Nothing in the tracing code reads it.
"""

import json
import sqlite3
import time
from pathlib import Path

from .config import ORDER_ID

SHOP_SCHEMA = """
CREATE TABLE orders (id TEXT PRIMARY KEY, items TEXT, total_cents INTEGER, status TEXT, refunds TEXT);
CREATE TABLE outbox (id INTEGER PRIMARY KEY, order_id TEXT, amount_cents INTEGER, at REAL, key TEXT UNIQUE);
CREATE TABLE tickets (id TEXT PRIMARY KEY, conversation_id TEXT, trace_id TEXT, span_id TEXT);
"""
LEDGER_SCHEMA = """
CREATE TABLE payments (
  id INTEGER PRIMARY KEY, order_id TEXT, amount_cents INTEGER, reason TEXT, at REAL, key TEXT UNIQUE
);
"""


class Store:
    def __init__(self, folder: Path):
        self.shop = sqlite3.connect(folder / "shop.db")
        self.ledger = sqlite3.connect(folder / "ledger.db")
        self.shop.row_factory = self.ledger.row_factory = sqlite3.Row

    @classmethod
    def create(cls, folder: Path) -> "Store":
        folder.mkdir(parents=True, exist_ok=False)
        store = cls(folder)
        store.shop.executescript(SHOP_SCHEMA)
        store.ledger.executescript(LEDGER_SCHEMA)
        items = [{"name": "blue mug", "qty": 2, "unit_price": 18.0}]
        with store.shop:
            store.shop.execute(
                "INSERT INTO orders VALUES (?, ?, ?, ?, ?)",
                (ORDER_ID, json.dumps(items), 3600, "delivered", "[]"),
            )
        return store

    def order(self, order_id: str) -> dict | None:
        row = self.shop.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        return dict(row) if row else None

    def pay(self, order_id: str, amount_cents: int, reason: str, key: str | None = None) -> bool:
        """Move money. With a key that was already used, nothing moves and the answer is False."""
        with self.ledger:
            cursor = self.ledger.execute(
                "INSERT INTO payments (order_id, amount_cents, reason, at, key) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT (key) DO NOTHING",
                (order_id, amount_cents, reason, time.time(), key),
            )
        return cursor.rowcount == 1

    def last_payment(self, order_id: str) -> dict:
        return self._payment("SELECT * FROM payments WHERE order_id = ? ORDER BY id DESC LIMIT 1", order_id)

    def payment_for(self, key: str) -> dict | None:
        return self._payment("SELECT * FROM payments WHERE key = ?", key)

    def _payment(self, query: str, value: str) -> dict | None:
        row = self.ledger.execute(query, (value,)).fetchone()
        if row is None:
            return None
        payment = {"refund_id": f"rf_{row['id']}", "amount": row["amount_cents"] / 100}
        return {**payment, "reason": row["reason"], "at": row["at"]}

    def note_refund_on_order(self, order_id: str, refund: dict) -> None:
        with self.shop:
            refunds = json.loads(self.order(order_id)["refunds"]) + [refund]
            self.shop.execute("UPDATE orders SET refunds = ? WHERE id = ?", (json.dumps(refunds), order_id))

    def write_receipt(self, order_id: str, amount_cents: int, key: str | None = None) -> bool:
        """Write a receipt. With a key that was already used, nothing is written and the answer is False."""
        with self.shop:
            cursor = self.shop.execute(
                "INSERT INTO outbox (order_id, amount_cents, at, key) VALUES (?, ?, ?, ?) "
                "ON CONFLICT (key) DO NOTHING",
                (order_id, amount_cents, time.time(), key),
            )
        return cursor.rowcount == 1

    def ticket(self, ticket_id: str) -> dict | None:
        """Where the last process that worked on this ticket was seen: its conversation, trace and span."""
        row = self.shop.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
        return dict(row) if row else None

    def remember_ticket(self, ticket_id: str, conversation_id: str, trace_id: str, span_id: str) -> None:
        with self.shop:
            self.shop.execute(
                "INSERT OR REPLACE INTO tickets VALUES (?, ?, ?, ?)",
                (ticket_id, conversation_id, trace_id, span_id),
            )

    def snapshot(self) -> dict:
        """Everything the outside world can see, for the comparison with the trace."""
        order = self.order(ORDER_ID)
        return {
            "ledger": [dict(r) for r in self.ledger.execute("SELECT * FROM payments ORDER BY id")],
            "outbox": [dict(r) for r in self.shop.execute("SELECT * FROM outbox ORDER BY id")],
            "order_refunds": json.loads(order["refunds"]),
        }

    def close(self) -> None:
        self.shop.close()
        self.ledger.close()
