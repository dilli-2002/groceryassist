"""Look up a customer's orders and the store's products. Nothing here changes data.

Your orders:  uv run python -m groceryassist.store orders --customer 135
One order:    uv run python -m groceryassist.store orders --customer 135 --order 5000
Products:     uv run python -m groceryassist.store products "milk"
"""

import argparse
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from difflib import get_close_matches
from typing import Any

import psycopg
from psycopg.rows import class_row

from groceryassist.config import get_settings
from groceryassist.rules import STORE_TZ


@dataclass(frozen=True)
class OrderSummary:
    order_id: int
    status: str  # scheduled, delivered or cancelled
    slot_start: datetime
    slot_end: datetime
    delivered_at: datetime | None
    total_amount: Decimal

    @property
    def was_late(self) -> bool:
        return self.delivered_at is not None and self.delivered_at > self.slot_end


@dataclass(frozen=True)
class OrderItem:
    name: str
    quantity: int
    unit_price: Decimal  # what the customer paid, not today's price


@dataclass(frozen=True)
class Order:
    summary: OrderSummary
    items: tuple[OrderItem, ...]


@dataclass(frozen=True)
class Product:
    name: str
    category: str
    price: Decimal


class Store:
    """The only place with SQL for orders and products.

    customer_id must come from the signed-in customer, never from their message or from
    the AI. Otherwise anyone could ask for someone else's orders.
    """

    def __init__(self, connection: psycopg.Connection) -> None:
        self.connection = connection

    def recent_orders(self, customer_id: int, limit: int = 5) -> list[OrderSummary]:
        """Latest delivery slot first, so upcoming orders come before past ones."""
        rows = self.connection.execute(
            """
            SELECT order_id, status, slot_start, slot_end, delivered_at, total_amount
            FROM orders
            WHERE customer_id = %s
            ORDER BY slot_start DESC, order_id DESC
            LIMIT %s
            """,
            (customer_id, limit),
        ).fetchall()
        return [to_summary(row) for row in rows]

    def order(self, customer_id: int, order_id: int) -> Order | None:
        """None if it does not exist or belongs to someone else, without saying which."""
        row = self.connection.execute(
            """
            SELECT order_id, status, slot_start, slot_end, delivered_at, total_amount
            FROM orders
            WHERE customer_id = %s AND order_id = %s
            """,
            (customer_id, order_id),
        ).fetchone()
        if row is None:
            return None
        with self.connection.cursor(row_factory=class_row(OrderItem)) as cursor:
            items = cursor.execute(
                """
                SELECT name, quantity, unit_price
                FROM order_items JOIN products USING (product_id)
                WHERE order_id = %s
                ORDER BY name
                """,
                (order_id,),
            ).fetchall()
        return Order(to_summary(row), tuple(items))

    def find_products(self, words: str, limit: int = 5) -> list[Product]:
        """Products matching any of the words, best match first.

        Postgres ignores word endings and small words, so "do you have any egg?" finds eggs.
        It does not forgive spelling: see similar_products.
        """
        with self.connection.cursor(row_factory=class_row(Product)) as cursor:
            return cursor.execute(
                """
                WITH search AS (
                    -- Any word may match. By default Postgres needs all of them.
                    SELECT replace(plainto_tsquery('english', %(words)s)::text, '&', '|')::tsquery
                        AS query
                ), listed AS (
                    SELECT name, category, price,
                           to_tsvector('english', name || ' ' || category) AS document
                    FROM products
                )
                SELECT name, category, price
                FROM listed, search
                WHERE document @@ query
                ORDER BY ts_rank(document, query) DESC, name
                LIMIT %(limit)s
                """,
                {"words": words, "limit": limit},
            ).fetchall()

    def similar_products(self, words: str, limit: int = 5) -> list[Product]:
        """Products with a similarly spelled word in their name.

        These are only guesses: "yogurt" finds yoghurt, but "beer" finds beef.
        """
        with self.connection.cursor(row_factory=class_row(Product)) as cursor:
            # Comparing every name is fine for a small catalogue.
            products = cursor.execute(
                "SELECT name, category, price FROM products ORDER BY name"
            ).fetchall()
        return closest(words, products)[:limit]


def closest(words: str, products: Sequence[Product]) -> list[Product]:
    wanted = letters(words)
    return [
        product
        for product in products
        if any(get_close_matches(word, wanted, n=1, cutoff=0.75) for word in letters(product.name))
    ]


def letters(text: str) -> list[str]:
    """The words that are long enough to compare by spelling."""
    return re.findall(r"[a-z]{4,}", text.lower())


def to_summary(row: Sequence[Any]) -> OrderSummary:
    """Postgres may answer in another time zone, but customers think in store time."""
    order_id, status, *times, total = row
    slot_start, slot_end, delivered_at = [time and time.astimezone(STORE_TZ) for time in times]
    return OrderSummary(order_id, status, slot_start, slot_end, delivered_at, total)


def describe(order: OrderSummary) -> str:
    slot = f"{order.slot_start:%a %d %b %Y, %H:%M} to {order.slot_end:%H:%M}"
    line = f"Order {order.order_id}: {order.status}, booked for {slot}, ${order.total_amount}"
    if order.delivered_at:
        line += f", arrived {order.delivered_at:%H:%M}{' (late)' if order.was_late else ''}"
    return line


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Look up orders and products.")
    commands = parser.add_subparsers(dest="command", required=True)
    orders = commands.add_parser("orders")
    orders.add_argument("--customer", type=int, required=True)
    orders.add_argument("--order", type=int)
    products = commands.add_parser("products")
    products.add_argument("words")
    args = parser.parse_args(argv)

    url = str(get_settings().database_readonly_url)
    with psycopg.connect(url, connect_timeout=5) as connection:
        store = Store(connection)
        if args.command == "products":
            lines = [f"{one.name}: ${one.price}" for one in store.find_products(args.words)]
        elif args.order is None:
            lines = [describe(one) for one in store.recent_orders(args.customer)]
        else:
            order = store.order(args.customer, args.order)
            lines = [describe(order.summary)] if order else []
            for item in order.items if order else ():
                lines.append(f"  {item.quantity} x {item.name} at ${item.unit_price}")
    print("\n".join(lines) or "Nothing found.")


if __name__ == "__main__":
    main()
