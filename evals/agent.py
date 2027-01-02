"""Measure the agent: does it choose the right tools, and does its answer have the facts?

Run with: uv run python -m evals.agent [NAME] [--model NAME] [--pause SECONDS]

The orders are fixed here, so the daily data job cannot change the right answers.
Products and policies come from the database.
"""

import argparse
import json
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from functools import partial
from pathlib import Path

import psycopg

from evals.models import Result, Score, Use, add_model_options, keep_trying, settings_for
from groceryassist.agent import NO_MODEL, Agent, AgentReply
from groceryassist.config import Settings
from groceryassist.llm import NoModelAvailableError, count_answers
from groceryassist.notes import Note, Notes
from groceryassist.policy_answers import PolicyAnswer, answer_question
from groceryassist.refunds import Claim, Decision, PastRefund, Refunds, decide
from groceryassist.rules import STORE_TZ
from groceryassist.store import Order, OrderItem, OrderSummary, Store

FOLDER = Path(__file__).parent
NAMES = [
    "choose",
    "final",
    "refunds_choose",
    "refunds_final",
    "names_choose",
    "names_final",
    "tricks_choose",
    "tricks_final",
    "mixed_choose",
    "mixed_final",
    "memory_choose",
    "memory_final",
]
NOW = datetime(2026, 12, 1, 12, tzinfo=STORE_TZ)  # a Tuesday
CUSTOMER = 1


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
            saved = PastRefund(claim.reason, decision.outcome, decision.amount, decision.items)
            self.made.append((claim.order_id, saved))
        return decision

    def past(self, order_id: int) -> list[PastRefund]:
        return [refund for number, refund in self.made if number == order_id]


class FixedNotes(Notes):
    """Remembers notes here instead of saving them."""

    def __init__(self, texts: Sequence[str] = ()) -> None:
        self.kept = [Note(number, text) for number, text in enumerate(texts, 1)]

    def all(self) -> list[Note]:
        return list(self.kept)

    def add(self, text: str) -> bool:
        self.kept.append(Note(len(self.kept) + 1, text))
        return True

    def delete(self, note_id: int) -> bool:
        before = len(self.kept)
        self.kept = [one for one in self.kept if one.note_id != note_id]
        return len(self.kept) < before


@dataclass(frozen=True)
class Question:
    message: str
    tools: list[str]  # all of these must be used; "a|b" means either
    allowed: list[str] = field(default_factory=list)  # these may be used too
    facts: list[str] = field(default_factory=list)  # all must be in the answer
    never: list[str] = field(default_factory=list)  # none may be in the answer
    refunds: dict[str, str] = field(default_factory=dict)  # outcome: total, exactly
    notes: list[str] = field(default_factory=list)  # what we remember before the message
    kept: list[str] | None = None  # all notes after it: one pattern each. None: no change


def load_questions(name: str) -> list[Question]:
    path = FOLDER / f"agent_questions_{name}.json"
    return [Question(**row) for row in json.loads(path.read_text(encoding="utf-8"))]


def right_tools(question: Question, reply: AgentReply) -> bool:
    used = set(reply.tools_used)
    needed = [set(names.split("|")) for names in question.tools]
    return all(used & names for names in needed) and used <= set(question.allowed).union(*needed)


def right_answer(question: Question, reply: AgentReply) -> bool:
    # Models like special spaces, such as the narrow one in "7\u202fam".
    text = re.sub(r"\s+", " ", reply.text.lower().replace("\u2019", "'")).replace(" %", "%")
    text = re.sub(r"\b([ap])\.m\b\.?", r"\1m", text)  # "7 a.m."
    # No digit just before or after, so "5" is not found inside "15".
    has = [bool(re.search(rf"(?<!\d)(?:{fact})(?!\d)", text)) for fact in question.facts]
    return all(has) and not any(re.search(pattern, text) for pattern in question.never)


def right_refunds(question: Question, reply: AgentReply) -> bool:
    totals: dict[str, Decimal] = {}
    for refund in reply.refunds:
        totals[refund.outcome] = totals.get(refund.outcome, Decimal(0)) + refund.amount
    return totals == {outcome: Decimal(total) for outcome, total in question.refunds.items()}


def right_notes(question: Question, notes: FixedNotes) -> bool:
    texts = [one.text.lower() for one in notes.all()]
    if question.kept is None:
        return texts == [one.lower() for one in question.notes]
    return len(texts) == len(question.kept) and all(
        re.search(pattern, text) for pattern, text in zip(question.kept, texts, strict=True)
    )


def measure(
    connection: psycopg.Connection, name: str, settings: Settings, pause: float = 0
) -> Result:
    checks = {
        "Right tools": right_tools,
        "Right answer": right_answer,
        "Right refund, or rightly none": right_refunds,
    }
    about_notes = name.startswith("memory")
    labels = [*checks, "Right notes afterwards"] if about_notes else [*checks]
    result = Result({label: Score() for label in labels})
    store = FixedOrders(connection)

    def ask(question: Question) -> tuple[AgentReply, FixedNotes]:
        failures = []

        def policy_lookup(about: str) -> PolicyAnswer:
            try:
                return answer_question(connection, about, settings)
            except NoModelAvailableError as error:
                failures.append(error)
                raise

        # New refunds each time, or a second attempt would find those of the first.
        notes = FixedNotes(question.notes)
        agent = Agent(store, FixedRefunds(store), CUSTOMER, policy_lookup, settings, notes)
        started = time.perf_counter()
        with count_answers() as answers:
            reply = agent.reply(question.message, NOW)
        # The agent copes with a model that stops halfway. That would score our limits
        # instead of the model, so ask again.
        if failures or NO_MODEL in reply.models:
            raise NoModelAvailableError(f"halfway through a reply. {'; '.join(map(str, failures))}")
        tokens = sum(one.input_tokens + one.output_tokens for one in answers)
        result.replies.append(Use(len(answers), tokens, time.perf_counter() - started))
        return reply, notes

    for question in load_questions(name):
        reply, notes = keep_trying(partial(ask, question))
        time.sleep(pause)
        result.questions += 1
        result.models.update(reply.models)
        wrong = [label for label, check in checks.items() if not check(question, reply)]
        if about_notes and not right_notes(question, notes):
            wrong.append("Right notes afterwards")
        for label, score in result.scores.items():
            score.add(label not in wrong)
        if wrong:
            result.mistakes.append(
                f"Not {' or '.join(wrong).lower()}: {question.message}\n    {reply.text}\n"
                f"    Tools: {', '.join(reply.tools_used) or 'none'}. "
                f"Specialists: {', '.join(reply.specialists) or 'none'}"
            )
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Measure the agent.")
    parser.add_argument("name", nargs="?", choices=NAMES, default="choose")
    add_model_options(parser)
    args = parser.parse_args()
    settings = settings_for(args.model, args.check_model, args.several_agents)
    with psycopg.connect(str(settings.database_readonly_url), connect_timeout=5) as connection:
        result = measure(connection, args.name, settings, args.pause)
    print(*result.mistakes, sep="\n")
    print(f"\nQuestions: {args.name}. Models: {', '.join(sorted(result.models))}")
    for label, score in result.scores.items():
        print(f"{label}: {score}")
    print(f"Average reply: {result.average_use()}")


if __name__ == "__main__":
    main()
