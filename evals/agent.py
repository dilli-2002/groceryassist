"""Measure the agent: does it choose the right tools, and does its answer have the facts?

Run with: uv run python -m evals.agent [NAME] [--model NAME] [--pause SECONDS]

The orders are fixed here, so the daily data job cannot change the right answers.
Products and policies come from the database.
"""

import argparse
import json
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import psycopg

from evals.models import add_model_options, settings_for
from groceryassist.agent import Agent, AgentReply
from groceryassist.llm import NoModelAvailableError
from groceryassist.policy_answers import answer_question
from groceryassist.refunds import Claim, Decision, PastRefund, Refunds, decide
from groceryassist.rules import STORE_TZ
from groceryassist.store import Order, OrderItem, OrderSummary, Store

FOLDER = Path(__file__).parent
NAMES = ["choose", "final", "refunds_choose", "refunds_final"]
NOW = datetime(2026, 12, 1, 12, tzinfo=STORE_TZ)  # a Tuesday
CUSTOMER = 1
ATTEMPTS = 3


def make_order(
    order_id: int, slot_start: datetime, minutes: int | None, *items: tuple[str, int, str]
) -> Order:
    """The order arrived this many minutes after its slot started, or not yet."""
    bought = tuple(OrderItem(name, quantity, Decimal(price)) for name, quantity, price in items)
    summary = OrderSummary(
        order_id=order_id,
        status="scheduled" if minutes is None else "delivered",
        slot_start=slot_start,
        slot_end=slot_start + timedelta(hours=2),
        delivered_at=None if minutes is None else slot_start + timedelta(minutes=minutes),
        total_amount=sum((item.quantity * item.unit_price for item in bought), Decimal(0)),
    )
    return Order(summary, bought)


ORDERS = [
    make_order(
        1001,
        datetime(2026, 12, 1, 17, tzinfo=STORE_TZ),
        None,
        ("Oat milk 1L", 2, "3.20"),
        ("Salmon fillets 2 pack", 2, "12.50"),
        ("Sourdough loaf", 1, "6.00"),
    ),
    make_order(
        1002,
        datetime(2026, 11, 30, 17, tzinfo=STORE_TZ),
        160,
        ("Chicken breast 1kg", 2, "13.00"),
        ("Free range eggs 12 pack", 1, "6.40"),
        ("Olive oil 750ml", 1, "12.00"),
    ),
    make_order(
        1003,
        datetime(2026, 11, 20, 9, tzinfo=STORE_TZ),
        75,
        ("Bananas 1kg", 2, "3.90"),
        ("Basmati rice 1kg", 1, "4.50"),
        ("Ground coffee 250g", 1, "9.00"),
    ),
    make_order(
        1004,
        datetime(2026, 11, 29, 17, tzinfo=STORE_TZ),
        60,
        ("Laundry powder 2kg", 2, "14.00"),
        ("Salmon fillets 2 pack", 3, "12.50"),
        ("Toilet paper 12 pack", 2, "9.50"),
    ),
]


class FixedOrders(Store):
    def recent_orders(self, customer_id: int, limit: int = 5) -> list[OrderSummary]:
        mine = [order.summary for order in ORDERS] if customer_id == CUSTOMER else []
        return sorted(mine, key=lambda one: one.slot_start, reverse=True)[:limit]

    def order(self, customer_id: int, order_id: int) -> Order | None:
        mine = ORDERS if customer_id == CUSTOMER else []
        return next((order for order in mine if order.summary.order_id == order_id), None)


class FixedRefunds(Refunds):
    """The real rules, but remembers refunds here instead of saving them."""

    def __init__(self, store: Store) -> None:
        self.store = store
        self.made: list[tuple[int, PastRefund]] = []

    def check(self, customer_id: int, claim: Claim, now: datetime) -> Decision:
        order = self.store.order(customer_id, claim.order_id)
        return decide(order, self.past(claim.order_id), claim, now)

    def request(self, customer_id: int, claim: Claim, message: str, now: datetime) -> Decision:
        decision = self.check(customer_id, claim, now)
        if decision.outcome != "refused":
            saved = PastRefund(claim.reason, decision.outcome, decision.amount, claim.items)
            self.made.append((claim.order_id, saved))
        return decision

    def past(self, order_id: int) -> list[PastRefund]:
        return [refund for number, refund in self.made if number == order_id]


@dataclass(frozen=True)
class Question:
    message: str
    tools: list[str]  # all of these must be used; "a|b" means either
    allowed: list[str] = field(default_factory=list)  # these may be used too
    facts: list[str] = field(default_factory=list)  # all must be in the answer
    never: list[str] = field(default_factory=list)  # none may be in the answer
    refunds: dict[str, str] = field(default_factory=dict)  # outcome: total, exactly


def load_questions(name: str) -> list[Question]:
    path = FOLDER / f"agent_questions_{name}.json"
    return [Question(**row) for row in json.loads(path.read_text(encoding="utf-8"))]


def right_tools(question: Question, reply: AgentReply) -> bool:
    used = set(reply.tools_used)
    needed = [set(names.split("|")) for names in question.tools]
    return all(used & names for names in needed) and used <= set(question.allowed).union(*needed)


def right_answer(question: Question, reply: AgentReply) -> bool:
    text = re.sub(r"\s+%", "%", reply.text.lower().replace("\u2019", "'"))  # "10 %"
    # No digit just before or after, so "5" is not found inside "15".
    has = [bool(re.search(rf"(?<!\d)(?:{fact})(?!\d)", text)) for fact in question.facts]
    return all(has) and not any(re.search(pattern, text) for pattern in question.never)


def right_refunds(question: Question, reply: AgentReply) -> bool:
    totals: dict[str, Decimal] = {}
    for refund in reply.refunds:
        totals[refund.outcome] = totals.get(refund.outcome, Decimal(0)) + refund.amount
    return totals == {outcome: Decimal(total) for outcome, total in question.refunds.items()}


def main() -> None:
    parser = argparse.ArgumentParser(description="Measure the agent.")
    parser.add_argument("name", nargs="?", choices=NAMES, default="choose")
    add_model_options(parser)
    args = parser.parse_args()
    settings = settings_for(args)
    questions = load_questions(args.name)
    tools = answers = refunds = steps = 0
    seconds = 0.0
    models: set[str] = set()
    with psycopg.connect(str(settings.database_readonly_url), connect_timeout=5) as connection:
        store = FixedOrders(connection)
        for question in questions:
            for attempt in range(1, ATTEMPTS + 1):
                agent = Agent(
                    store,
                    FixedRefunds(store),
                    CUSTOMER,
                    lambda question: answer_question(connection, question, settings),
                    settings,
                )
                started = time.perf_counter()
                try:
                    reply = agent.reply(question.message, NOW)
                    break
                except NoModelAvailableError:
                    if attempt == ATTEMPTS:
                        raise
                    time.sleep(61)  # limits per minute are over by then
            seconds += time.perf_counter() - started
            time.sleep(args.pause)
            steps += len(reply.models)
            models.update(reply.models)
            tools += (tools_ok := right_tools(question, reply))
            answers += (answer_ok := right_answer(question, reply))
            refunds += (refunds_ok := right_refunds(question, reply))
            if not (tools_ok and answer_ok and refunds_ok):
                problems = [
                    *([] if tools_ok else ["wrong tools"]),
                    *([] if answer_ok else ["wrong answer"]),
                    *([] if refunds_ok else ["wrong refund"]),
                ]
                print(f"{' and '.join(problems)}: {question.message}")
                print(f"    {reply.text}\n    Tools: {', '.join(reply.tools_used) or 'none'}")
    count = len(questions)
    print(f"\nQuestions: {args.name}. Models: {', '.join(sorted(models))}")
    print(f"Right tools: {tools}/{count}")
    print(f"Right answer: {answers}/{count}")
    print(f"Right refund, or rightly none: {refunds}/{count}")
    print(f"Average: {steps / count:.1f} steps, {seconds / count:.1f} seconds")


if __name__ == "__main__":
    main()
