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
CREATE TABLE outbox (id INTEGER PRIMARY KEY, order_id TEXT, amount_cents INTEGER, at REAL);
"""
LEDGER_SCHEMA = """
CREATE TABLE payments (id INTEGER PRIMARY KEY, order_id TEXT, amount_cents INTEGER, reason TEXT, at REAL);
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

    def pay(self, order_id: str, amount_cents: int, reason: str) -> str:
        with self.ledger:
            cursor = self.ledger.execute(
                "INSERT INTO payments (order_id, amount_cents, reason, at) VALUES (?, ?, ?, ?)",
                (order_id, amount_cents, reason, time.time()),
            )
        return f"rf_{cursor.lastrowid}"

    def note_refund_on_order(self, order_id: str, refund: dict) -> None:
        with self.shop:
            refunds = json.loads(self.order(order_id)["refunds"]) + [refund]
            self.shop.execute("UPDATE orders SET refunds = ? WHERE id = ?", (json.dumps(refunds), order_id))

    def write_receipt(self, order_id: str, amount_cents: int) -> None:
        with self.shop:
            self.shop.execute(
                "INSERT INTO outbox (order_id, amount_cents, at) VALUES (?, ?, ?)",
                (order_id, amount_cents, time.time()),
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
