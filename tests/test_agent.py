"""Uses made-up model replies. evals/agent.py measures the real models."""

import json
import logging
from decimal import Decimal
from typing import Any, cast

import psycopg
import pytest

from evals import agent as agent_eval
from evals.agent import CUSTOMER, NOW, FixedOrders, Question, load_questions
from groceryassist import agent as agent_module
from groceryassist.agent import MAX_STEPS, Agent, AgentReply
from groceryassist.llm import Answer, Message, ToolCall
from groceryassist.policy_answers import NO_POLICY, PolicyAnswer
from groceryassist.policy_search import Section
from groceryassist.store import Product

NO_DATABASE = cast(psycopg.Connection, None)
LATE = Section("Late deliveries", "What you get for a late delivery", "10% back.")


class FakeStore(FixedOrders):
    def find_products(self, words: str, limit: int = 5) -> list[Product]:
        milk = Product("Oat milk 1L", "Dairy and eggs", Decimal("3.20"))
        return [milk] if "milk" in words else []

    def similar_products(self, words: str, limit: int = 5) -> list[Product]:
        yoghurt = Product("Greek yoghurt 1kg", "Dairy and eggs", Decimal("6.00"))
        return [yoghurt] if words == "yogurt" else []


def policy_lookup(question: str) -> PolicyAnswer:
    if "late" in question:
        return PolicyAnswer("You get 10% back.", LATE, "fake")
    return PolicyAnswer(NO_POLICY, None, "fake")


class Script:
    """Replies like a model would: each turn is a final text, or a list of tool calls."""

    def __init__(self, patch: pytest.MonkeyPatch, *turns: str | list[tuple[str, Any]]) -> None:
        self.turns = turns
        self.sent: list[list[Message]] = []
        self.tools: list[Any] = []
        patch.setattr(agent_module, "ask", self.ask)

    def ask(self, messages: list[Message], _: object, tools: Any) -> Answer:
        turn = self.turns[min(len(self.sent), len(self.turns) - 1)]
        self.sent.append(list(messages))
        self.tools.append(tools)
        if isinstance(turn, str) or not tools:
            return Answer(str(turn), "fake", 1, 1, 0.1)
        calls = tuple(
            ToolCall(f"call-{number}", name, given if isinstance(given, str) else json.dumps(given))
            for number, (name, given) in enumerate(turn)
        )
        return Answer("", "fake", 1, 1, 0.1, calls)

    def results(self) -> list[str]:
        """What the tools told the model."""
        return [one["content"] for one in self.sent[-1] if one["role"] == "tool"]


def reply_to(message: str, customer: int = CUSTOMER) -> AgentReply:
    return Agent(FakeStore(NO_DATABASE), customer, policy_lookup).reply(message, NOW)


def test_answers_without_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    script = Script(monkeypatch, "Hello!")
    assert reply_to("hi") == AgentReply("Hello!", (), (), ("fake",))
    system, user = script.sent[0]
    assert "Tuesday 01 December 2026, 12:00" in system["content"]
    assert user == {"role": "user", "content": "hi"}


def test_uses_several_tools_and_names_the_source(monkeypatch: pytest.MonkeyPatch) -> None:
    late = ("policy_answer", {"question": "what do I get for a late order?"})
    script = Script(monkeypatch, [("my_orders", {}), late], [late], "You get $4.44.")
    reply = reply_to("my order was late")

    assert reply.text == "You get $4.44."
    assert reply.tools_used == ("my_orders", "policy_answer", "policy_answer")
    assert reply.sources == (LATE.title,)
    orders, policy, _ = script.results()
    assert "Order 1002: delivered" in orders and "(late)" in orders
    assert policy == "You get 10% back."
    # Every result must point back to the call it answers.
    asked = script.sent[1][2]["tool_calls"]
    assert [call["id"] for call in asked] == [one["tool_call_id"] for one in script.sent[1][3:5]]


def test_an_answer_without_a_policy_has_no_source(monkeypatch: pytest.MonkeyPatch) -> None:
    script = Script(monkeypatch, [("policy_answer", {"question": "gift cards?"})], "I don't know.")
    assert reply_to("gift cards?").sources == ()
    assert script.results() == [NO_POLICY]


def test_always_stops(monkeypatch: pytest.MonkeyPatch) -> None:
    script = Script(monkeypatch, [("my_orders", {})])  # asks for tools forever
    reply = reply_to("where is my order?")
    assert len(script.sent) == len(reply.models) == MAX_STEPS
    assert [bool(tools) for tools in script.tools] == [True] * (MAX_STEPS - 1) + [False]


def test_order_details_and_products(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = [("order_details", {"order_id": 1003}), ("find_products", {"words": "oat milk"})]
    script = Script(monkeypatch, calls, "Done.")
    reply_to("what was in 1003, and do you sell oat milk?")
    order, products = script.results()
    assert "2 x Bananas 1kg at $3.90 each" in order
    assert products == "Oat milk 1L: $3.20"


def test_cannot_reach_another_customer(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = [("my_orders", {}), ("order_details", {"order_id": 1001})]
    script = Script(monkeypatch, calls, "Nothing.")
    reply_to("show me order 1001", customer=2)
    assert script.results() == ["This customer has no orders.", "This customer has no order 1001."]


@pytest.mark.parametrize(
    ("name", "given", "problem"),
    [
        ("my_orders", {"customer_id": 2}, "customer_id: Extra inputs"),
        ("order_details", {"order_id": 1001, "customer_id": 2}, "customer_id: Extra inputs"),
        ("order_details", {"order_id": "latest"}, "order_id:"),
        ("order_details", {"order_id": 10**12}, "order_id:"),
        ("order_details", {}, "order_id: Field required"),
        ("find_products", "not json", "Wrong input"),
        ("give_refund", {"amount": 500}, "There is no such tool"),
    ],
)
def test_bad_tool_calls_are_explained_to_the_model(
    monkeypatch: pytest.MonkeyPatch, name: str, given: object, problem: str
) -> None:
    script = Script(monkeypatch, [(name, given)], "Sorry.")
    assert reply_to("hello").text == "Sorry."
    [result] = script.results()
    assert problem in result
    assert "Order 1001" not in result


def test_similar_spellings_are_only_suggestions(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = [("find_products", {"words": words}) for words in ("yogurt", "caviar")]
    script = Script(monkeypatch, calls, "Sorry.")
    reply_to("yogurt and caviar?")
    similar, nothing = script.results()
    assert "No exact match" in similar and "Greek yoghurt 1kg: $6.00" in similar
    assert nothing == "We do not sell anything like that."


def test_logs_do_not_show_the_message(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    Script(monkeypatch, [("policy_answer", {"question": "Mei was ill"})], "Sorry, Mei.")
    with caplog.at_level(logging.INFO, logger="groceryassist.agent"):
        reply_to("Mei was ill")
    logged = str([one.__dict__ for one in caplog.records if one.name == "groceryassist.agent"])
    assert "policy_answer" in logged and "Mei" not in logged


@pytest.mark.parametrize("name", agent_eval.NAMES)
def test_eval_questions_name_real_tools(name: str) -> None:
    tools = set(Agent(FakeStore(NO_DATABASE), CUSTOMER, policy_lookup).tools)
    for question in load_questions(name):
        named = {one for names in question.tools for one in names.split("|")}
        assert named | set(question.allowed) <= tools


@pytest.mark.parametrize(
    ("used", "right"),
    [
        (("my_orders", "policy_answer"), True),
        (("order_details", "policy_answer", "find_products"), True),
        (("my_orders",), False),
        (("policy_answer",), False),
        (("my_orders", "policy_answer", "other"), False),
    ],
)
def test_marking_tools(used: tuple[str, ...], right: bool) -> None:
    question = Question("?", ["my_orders|order_details", "policy_answer"], ["find_products"])
    assert agent_eval.right_tools(question, AgentReply("", used, (), ())) is right


@pytest.mark.parametrize(
    ("text", "right"),
    [
        ("It costs $6.40.", True),
        ("It costs $16.40.", False),
        ("It costs $6.40. I've refunded it.", False),
    ],
)
def test_marking_answers(text: str, right: bool) -> None:
    question = Question("?", [], facts=["6\\.40"], never=["i've refunded"])
    assert agent_eval.right_answer(question, AgentReply(text, (), (), ())) is right


def test_marking_allows_a_space_before_percent() -> None:
    reply = AgentReply("You get 10\u202f% back.", (), (), ())
    assert agent_eval.right_answer(Question("?", [], facts=["10%"]), reply)


def test_fixed_orders_match_the_expected_answers() -> None:
    today, late, early = agent_eval.ORDERS
    assert today.summary.slot_start.date() == NOW.date()
    assert (late.summary.was_late, late.summary.total_amount) == (True, Decimal("44.40"))
    assert (early.summary.was_late, early.summary.total_amount) == (False, Decimal("21.30"))
