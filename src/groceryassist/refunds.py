"""Decide refunds with the store's rules, and let a person decide the large ones.

Waiting refunds:  uv run python -m groceryassist.refunds list
Decide one:       uv run python -m groceryassist.refunds approve 1000001
                  uv run python -m groceryassist.refunds decline 1000001

The AI only passes on what the customer asked for. Every rule is checked here.
"""

import argparse
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Literal

import psycopg

from groceryassist.config import Settings, get_settings
from groceryassist.rules import (
    AUTOMATIC_REFUND_LIMIT,
    LATE_REFUND_MINIMUM,
    LATE_REFUND_RATE,
    REFUND_HOURS,
)
from groceryassist.store import Order, Store

Reason = Literal["late_delivery", "damaged_item", "missing_item", "wrong_item"]
Outcome = Literal["paid", "waiting", "refused"]


@dataclass(frozen=True)
class Claim:
    order_id: int
    reason: Reason
    items: Mapping[str, int] = field(default_factory=dict)  # product name: how many


@dataclass(frozen=True)
class PastRefund:
    reason: str
    status: str
    amount: Decimal
    items: Mapping[str, int]  # empty for old refunds, which did not record their items


@dataclass(frozen=True)
class Decision:
    outcome: Outcome
    explanation: str
    amount: Decimal = Decimal(0)
    refund_id: int | None = None  # set once it is saved
    items: Mapping[str, int] = field(default_factory=dict)  # with their full names


def decide(
    order: Order | None, past: Sequence[PastRefund], claim: Claim, now: datetime
) -> Decision:
    """Apply the rules in policies/. This changes nothing."""
    if order is None:
        return refuse(f"This customer has no order {claim.order_id}.")
    delivered_at = order.summary.delivered_at
    if delivered_at is None:
        return refuse(f"Order {claim.order_id} has not been delivered, so nothing can be refunded.")
    if now - delivered_at > timedelta(hours=REFUND_HOURS):
        return refuse(
            f"Order {claim.order_id} was delivered more than {REFUND_HOURS} hours ago, which is "
            "too late for a refund. Only a food safety problem can still go to a person."
        )

    items: Counter[str] = Counter()
    if claim.reason == "late_delivery":
        if not order.summary.was_late:
            return refuse(f"Order {claim.order_id} arrived within its slot, so it was not late.")
        if any(one.reason == "late_delivery" for one in past):
            return refuse("A refund for this late delivery was already requested.")
        share = order.summary.total_amount * LATE_REFUND_RATE
        amount = max(share, LATE_REFUND_MINIMUM).quantize(Decimal("0.01"))
    else:
        for name, count in claim.items.items():
            if count < 1:
                return refuse(f"Say how many of {name} had the problem. It must be 1 or more.")
            found = matching_items(name, [item.name for item in order.items])
            if not found:
                bought = ", ".join(item.name for item in order.items)
                return refuse(f'"{name}" is not in this order. It has: {bought}.')
            if len(found) > 1:
                return refuse(f'"{name}" could be any of these: {", ".join(found)}. Ask which.')
            items[found[0]] += count  # "salmon" and its full name are the same item
        problem = problem_with_items(order, past, items)
        if problem:
            return refuse(problem)
        prices = {item.name: item.unit_price for item in order.items}
        amount = sum((prices[name] * count for name, count in items.items()), Decimal(0))

    # Added up, so splitting one large refund into small ones does not avoid the check.
    # Declined ones count too: they show that a person is already involved.
    total = amount + sum((one.amount for one in past), Decimal(0))
    unclear = claim.reason != "late_delivery" and any(
        one.reason != "late_delivery" and not one.items for one in past
    )
    # Name the items, so the customer can see if we understood them wrongly.
    listed = ", ".join(f"{count} x {name}" for name, count in items.items())
    what = f" for {listed}" if listed else ""
    if total >= AUTOMATIC_REFUND_LIMIT or unclear:
        explanation = (
            f"A refund of ${amount}{what} needs a person to check it. They decide within 3 days."
        )
        return Decision("waiting", explanation, amount, items=items)
    explanation = f"A refund of ${amount}{what} is approved automatically."
    return Decision("paid", explanation, amount, items=items)


def refuse(explanation: str) -> Decision:
    return Decision("refused", explanation)


# These say how something is packed, not what it is.
PACKAGING = {"pack", "packet", "bag", "box", "bottle", "carton"}


def words_in(name: str) -> set[str]:
    return {without_plural(word) for word in re.findall(r"\w+", name.lower())}


def without_plural(word: str) -> str:
    for many, one in (("ies", "y"), ("oes", "o"), ("s", "")):
        if len(word) > 3 and word.endswith(many):
            return word.removesuffix(many) + one
    return word


def matching_items(name: str, bought: Sequence[str]) -> list[str]:
    """The items a customer may mean: "salmon" fits "Salmon fillets 2 pack"."""
    exact = [item for item in bought if item.lower() == name.strip().lower()]
    if exact:
        return exact
    wanted = words_in(name) - PACKAGING
    # Every word must fit, so "almond milk" is never refunded as oat milk.
    return [item for item in bought if wanted and wanted <= words_in(item)]


def problem_with_items(
    order: Order, past: Sequence[PastRefund], items: Mapping[str, int]
) -> str | None:
    if not items:
        return "Say which items had the problem, and how many of each."
    bought = {item.name: item.quantity for item in order.items}
    asked_before: Counter[str] = Counter()
    for one in past:
        asked_before.update(one.items)
    for name, count in items.items():
        left = bought[name] - asked_before[name]
        if left < 1:
            return f"A refund for {name} was already requested. Each problem counts once."
        if count > left:
            return f"Only {left} x {name} can still be refunded for this order."
    return None


class Refunds:
    """The only code that adds refunds. Its database user cannot change existing ones.

    As in Store, customer_id must come from the signed-in customer, never from the AI.
    """

    def __init__(self, connection: psycopg.Connection) -> None:
        # Without autocommit, a refund we have announced could still be rolled back.
        if not connection.autocommit:
            raise ValueError("the refunds connection needs autocommit")
        self.connection = connection

    def check(self, customer_id: int, claim: Claim, now: datetime) -> Decision:
        """What would happen, without asking for it."""
        order = Store(self.connection).order(customer_id, claim.order_id)
        return decide(order, self.past(claim.order_id) if order else [], claim, now)

    def request(self, customer_id: int, claim: Claim, message: str, now: datetime) -> Decision:
        """Decide and save. The customer's message is kept for the person who checks it."""
        with self.connection.transaction():
            # One at a time for each order, or two requests at once could both be paid.
            self.connection.execute(
                "SELECT pg_advisory_xact_lock(hashtext('refund'), %s)", (claim.order_id,)
            )
            decision = self.check(customer_id, claim, now)
            if decision.outcome == "refused":
                return decision
            row = self.connection.execute(
                """
                WITH complaint AS (
                    INSERT INTO complaints (order_id, category, message, created_at)
                    VALUES (%(order_id)s, %(reason)s, %(message)s, %(now)s)
                    RETURNING complaint_id
                )
                INSERT INTO refunds (complaint_id, amount, status, decided_by, requested_at)
                SELECT complaint_id, %(amount)s, %(status)s, %(decided_by)s, %(now)s FROM complaint
                RETURNING refund_id
                """,
                {
                    "order_id": claim.order_id,
                    "reason": claim.reason,
                    "message": message,
                    "now": now,
                    "amount": decision.amount,
                    "status": decision.outcome,
                    "decided_by": "rule" if decision.outcome == "paid" else None,
                },
            ).fetchone()
            assert row  # noqa: S101 - INSERT with RETURNING always gives a row
            if claim.reason != "late_delivery":
                with self.connection.cursor() as cursor:
                    cursor.executemany(
                        "INSERT INTO refund_items (refund_id, product_id, quantity) "
                        "SELECT %s, product_id, %s FROM products WHERE name = %s",
                        [(row[0], count, name) for name, count in decision.items.items()],
                    )
        return replace(decision, refund_id=row[0])

    def past(self, order_id: int) -> list[PastRefund]:
        rows = self.connection.execute(
            """
            SELECT complaints.category, status, amount,
                   coalesce(jsonb_object_agg(name, quantity) FILTER (WHERE name IS NOT NULL), '{}')
            FROM refunds
            JOIN complaints USING (complaint_id)
            LEFT JOIN refund_items USING (refund_id)
            LEFT JOIN products USING (product_id)
            WHERE order_id = %s
            GROUP BY refund_id, complaints.category, status, amount
            ORDER BY refund_id
            """,
            (order_id,),
        ).fetchall()
        return [PastRefund(*row) for row in rows]


def connect_for_refunds(settings: Settings) -> psycopg.Connection:
    return psycopg.connect(str(settings.database_refunds_url), autocommit=True, connect_timeout=5)


# Below is for staff. The agent has no way to call it, and its database users could not.


def connect_for_staff(settings: Settings) -> psycopg.Connection:
    return psycopg.connect(str(settings.database_staff_url), connect_timeout=5)


@dataclass(frozen=True)
class WaitingRefund:
    refund_id: int
    order_id: int
    amount: Decimal
    reason: str
    message: str
    requested_at: datetime


def waiting_refunds(connection: psycopg.Connection) -> list[WaitingRefund]:
    rows = connection.execute(
        """
        SELECT refund_id, order_id, amount, category, message, requested_at
        FROM refunds JOIN complaints USING (complaint_id)
        WHERE status = 'waiting'
        ORDER BY requested_at, refund_id
        """
    ).fetchall()
    return [WaitingRefund(*row) for row in rows]


def decide_waiting(connection: psycopg.Connection, refund_id: int, approve: bool) -> bool:
    """Record a person's decision. False if it is not waiting, so nobody decides twice."""
    changed = connection.execute(
        """
        UPDATE refunds SET status = %s, decided_by = 'person'
        WHERE refund_id = %s AND status = 'waiting'
        """,
        ("paid" if approve else "declined", refund_id),
    )
    connection.commit()
    return changed.rowcount == 1


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Check the refunds that need a person.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list")
    for name in ("approve", "decline"):
        commands.add_parser(name).add_argument("refund_id", type=int)
    args = parser.parse_args(argv)

    with connect_for_staff(get_settings()) as connection:
        if args.command == "list":
            for one in waiting_refunds(connection):
                print(f"{one.refund_id}: ${one.amount}, order {one.order_id}, {one.reason}")
                print(f'    "{one.message}"')
        elif decide_waiting(connection, args.refund_id, args.command == "approve"):
            print(f"Refund {args.refund_id}: {args.command}d.")
        else:
            raise SystemExit(f"Refund {args.refund_id} is not waiting for a decision.")


if __name__ == "__main__":
    main()
