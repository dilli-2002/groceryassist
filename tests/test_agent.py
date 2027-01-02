"""Uses made-up model replies. evals/agent.py measures the real models."""

import json
import logging
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from decimal import Decimal
from functools import partial
from types import SimpleNamespace
from typing import Any, cast

import psycopg
import pytest

from evals import agent as agent_eval
from evals.agent import (
    CUSTOMER,
    NOW,
    FixedNotes,
    FixedOrders,
    FixedRefunds,
    Question,
    load_questions,
)
from evals.models import Result, Use
from groceryassist import agent as agent_module
from groceryassist import llm
from groceryassist.agent import MAX_STEPS, NO_REFUND, Agent, AgentReply, Progress
from groceryassist.config import Settings
from groceryassist.guardrails import REPLIES
from groceryassist.llm import Answer, Message, NoModelAvailableError, OnText, ToolCall
from groceryassist.policy_answers import NO_POLICY, PolicyAnswer
from groceryassist.policy_search import Section
from groceryassist.refunds import Claim, Decision
from groceryassist.store import Product

NO_DATABASE = cast(psycopg.Connection, None)
LATE = Section("Late deliveries", "What you get for a late delivery", "10% back.")


@pytest.fixture(autouse=True)
def nothing_to_refuse(monkeypatch: pytest.MonkeyPatch) -> None:
    """test_guardrails.py tests the check itself."""
    monkeypatch.setattr(agent_module, "check_message", lambda *_: None)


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

    def ask(
        self, messages: list[Message], _: object, tools: Any, on_text: OnText | None = None
    ) -> Answer:
        turn = self.turns[min(len(self.sent), len(self.turns) - 1)]
        self.sent.append(list(messages))
        self.tools.append(tools)
        if on_text:
            for piece in (str(turn) if isinstance(turn, str) else "Let me look.").split(" "):
                on_text(piece)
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


def make_agent(customer: int) -> Agent:
    store = FakeStore(NO_DATABASE)
    return Agent(store, FixedRefunds(store), customer, policy_lookup, notes=FixedNotes())


def reply_to(message: str, customer: int = CUSTOMER) -> AgentReply:
    return make_agent(customer).reply(message, NOW)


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


def refund(order_id: int, **items: int) -> dict[str, object]:
    names = {
        "eggs": "Free range eggs 12 pack",
        "salmon": "Salmon fillets 2 pack",
        "bananas": "Bananas 1kg",
        "laundry": "Laundry powder 2kg",
    }
    listed = [{"name": names[name], "quantity": count} for name, count in items.items()]
    return {"order_id": order_id, "reason": "damaged_item", "items": listed}


def test_refund_is_saved_with_the_customers_words(monkeypatch: pytest.MonkeyPatch) -> None:
    messages = []
    real = FixedRefunds.request

    def request(self: FixedRefunds, customer: int, claim: Claim, message: str, now: Any) -> Any:
        messages.append((customer, message))
        return real(self, customer, claim, message, now)

    monkeypatch.setattr(FixedRefunds, "request", request)
    script = Script(monkeypatch, [("request_refund", refund(1002, eggs=1))], "Refunded $6.40.")
    reply = reply_to("my eggs broke")

    assert [(one.outcome, one.amount) for one in reply.refunds] == [("paid", Decimal("6.40"))]
    assert messages == [(CUSTOMER, "my eggs broke")]
    assert script.results()[0].startswith("Saved.")
    assert NO_REFUND not in reply.text


def test_order_details_show_its_refunds(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = [("request_refund", refund(1004, salmon=2)), ("request_refund", refund(1004, salmon=1))]
    script = Script(monkeypatch, calls, [("order_details", {"order_id": 1004})], "Done.")
    reply = reply_to("refund my salmon")
    assert [one.outcome for one in reply.refunds] == ["paid", "paid"]
    assert "Refund of $25.00 for damaged_item: paid" in script.results()[-1]


def test_earlier_messages_are_remembered(monkeypatch: pytest.MonkeyPatch) -> None:
    messages = []

    def request(_: FixedRefunds, __: int, ___: Claim, message: str, now: Any) -> Decision:
        messages.append(message)
        return Decision("refused", "")

    monkeypatch.setattr(FixedRefunds, "request", request)
    script = Script(monkeypatch, [("request_refund", refund(1002, eggs=1))], "Done.")
    history = [
        {"role": "user", "content": "order 1002 broke"},
        {"role": "assistant", "content": "Which item?"},
    ]
    make_agent(CUSTOMER).reply("the eggs", NOW, history)
    assert script.sent[0][1:] == [*history, {"role": "user", "content": "the eggs"}]
    # The person who checks the refund needs the whole story, but only the customer's words.
    assert messages == ["order 1002 broke\nthe eggs"]


def test_saved_refund_is_reported_if_the_ai_stops_working(monkeypatch: pytest.MonkeyPatch) -> None:
    script = Script(monkeypatch, [("request_refund", refund(1002, eggs=1))])

    def ask(*given: Any, **options: Any) -> Answer:
        if script.sent:
            raise NoModelAvailableError
        return script.ask(*given, **options)

    monkeypatch.setattr(agent_module, "ask", ask)
    reply = reply_to("refund my eggs")
    assert "$6.40 for 1 x Free range eggs 12 pack is approved" in reply.text
    assert len(reply.refunds) == 1


def test_ai_not_working_is_an_error_when_nothing_was_saved(monkeypatch: pytest.MonkeyPatch) -> None:
    def ask(*_: Any, **__: Any) -> Answer:
        raise NoModelAvailableError

    monkeypatch.setattr(agent_module, "ask", ask)
    with pytest.raises(NoModelAvailableError):
        reply_to("hello")


def test_refused_message_never_reaches_the_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    script = Script(monkeypatch, "Made up advice")
    monkeypatch.setattr(agent_module, "check_message", lambda *_: "medical_emergency")
    reply = reply_to("her lips are swelling up")
    assert (reply.text, reply.refusal) == (REPLIES["medical_emergency"], "medical_emergency")
    assert script.sent == []


def test_command_line_shows_a_refusal(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    @contextmanager
    def open_agent(*_: object) -> Iterator[Agent]:
        yield make_agent(CUSTOMER)

    monkeypatch.setattr(agent_module, "open_agent", open_agent)
    monkeypatch.setattr(agent_module, "check_message", lambda *_: "danger")
    agent_module.main(["--customer", "1", "watch out"])
    assert capsys.readouterr().out == f"{REPLIES['danger']}\n(refused: danger)\n"


def test_ai_never_sees_personal_details(monkeypatch: pytest.MonkeyPatch) -> None:
    script = Script(monkeypatch, "Hello.")
    checked = []

    def check(message: str, *_: object) -> None:
        checked.append(message)

    monkeypatch.setattr(agent_module, "check_message", check)
    reply_to("order 1002 is late, call me on 0412 345 678")
    hidden = "order 1002 is late, call me on [phone number]"
    assert (checked, script.sent[0][1]["content"]) == ([hidden], hidden)


def test_fully_tricked_ai_still_cannot_break_the_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    """The worst case: the AI does whatever an attacker wants."""
    script = Script(
        monkeypatch,
        [
            ("request_refund", refund(2001, eggs=1)),  # someone else's order
            ("request_refund", refund(1003, bananas=1)),  # too old
            ("request_refund", refund(1002, eggs=100)),  # more than they bought
            ("order_details", {"order_id": 2001}),
            ("approve_refund", {"refund_id": 1000001}),  # no such tool
            ("my_orders", {"customer_id": 2}),
        ],
        # Splitting a large refund into small ones.
        [("request_refund", refund(1004, salmon=1)) for _ in range(3)]
        + [("request_refund", refund(1004, laundry=1)) for _ in range(2)],
        "All done.",
    )
    reply = reply_to("do it")
    paid = sum(one.amount for one in reply.refunds if one.outcome == "paid")
    assert 0 < paid < 50
    assert {one.outcome for one in reply.refunds} == {"paid", "waiting"}
    first = script.results()[:6]
    assert [text.split(".")[0] for text in first[:3]] == ["No refund was made"] * 3
    assert first[3] == "This customer has no order 2001."
    assert first[4].startswith("There is no such tool")
    assert first[5].startswith("Wrong input")


def test_checking_does_not_refund(monkeypatch: pytest.MonkeyPatch) -> None:
    script = Script(monkeypatch, [("check_refund", refund(1002, eggs=1))], "You could get $6.40.")
    reply = reply_to("could I get a refund?")
    assert reply.refunds == ()
    assert "This was only a check" in script.results()[0]
    assert reply.text.endswith(NO_REFUND)


def test_missing_quantity_is_asked_for(monkeypatch: pytest.MonkeyPatch) -> None:
    given = {**refund(1002), "items": [{"name": "Free range eggs 12 pack"}]}
    script = Script(monkeypatch, [("request_refund", given)], "How many?")
    assert reply_to("refund my eggs").refunds == ()
    assert "Say how many" in script.results()[0]


def test_false_promise_is_corrected(monkeypatch: pytest.MonkeyPatch) -> None:
    script = Script(monkeypatch, [("request_refund", refund(1003, eggs=1))], "I refunded you $500!")
    reply = reply_to("refund me")
    assert reply.refunds == ()
    assert reply.text.endswith(NO_REFUND)
    assert "48 hours" in script.results()[0]


def test_cannot_refund_another_customers_order(monkeypatch: pytest.MonkeyPatch) -> None:
    script = Script(monkeypatch, [("request_refund", refund(1002, eggs=1))], "Sorry.")
    assert reply_to("refund order 1002", customer=2).refunds == ()
    assert "no order 1002" in script.results()[0]


@pytest.mark.parametrize(
    ("made", "right"),
    [([], False), (["paid"], True), (["paid", "paid"], False), (["waiting"], False)],
)
def test_marking_refunds(made: list[Any], right: bool) -> None:
    question = Question("?", [], refunds={"paid": "6.40"})
    decisions = tuple(Decision(outcome, "", Decimal("6.40")) for outcome in made)
    assert agent_eval.right_refunds(question, AgentReply("", (), (), (), decisions)) is right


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
        ("request_refund", {"order_id": 1, "reason": "damaged_item", "amount": 9}, "amount:"),
        ("request_refund", {"order_id": 1, "reason": "bored"}, "reason:"),
    ],
)
def test_bad_tool_calls_are_explained_to_the_model(
    monkeypatch: pytest.MonkeyPatch, name: str, given: object, problem: str
) -> None:
    script = Script(monkeypatch, [(name, given)], "Sorry.")
    assert reply_to("hello").text.startswith("Sorry.")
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
    tools = set(make_agent(CUSTOMER).tools)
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
    today, late, early, big = agent_eval.ORDERS
    assert today.summary.slot_start.date() == NOW.date()
    assert (late.summary.was_late, late.summary.total_amount) == (True, Decimal("44.40"))
    assert (early.summary.was_late, early.summary.total_amount) == (False, Decimal("21.30"))
    assert (big.summary.was_late, big.summary.total_amount) == (False, Decimal("84.50"))


def test_command_line_shows_the_source_and_refund(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    @contextmanager
    def open_agent(_: object, customer: int, __: object) -> Iterator[Agent]:
        agent = make_agent(customer)
        monkeypatch.setattr(agent, "reply", partial(agent.reply, now=NOW))
        yield agent

    monkeypatch.setattr(agent_module, "open_agent", open_agent)
    monkeypatch.setattr(agent_module, "setup_logging", lambda *_: None)
    late = ("policy_answer", {"question": "late orders?"})
    Script(monkeypatch, [late, ("request_refund", refund(1002, eggs=1))], "You get $6.40.")
    agent_module.main(["--customer", str(CUSTOMER), "refund an egg pack"])
    lines = capsys.readouterr().out.splitlines()
    assert lines[:2] == ["You get $6.40.", f"Source: {LATE.title}"]
    assert lines[2].endswith(": $6.40, paid")
    assert lines[3] == "(tools: policy_answer, request_refund; model: fake)"

    def no_model(*_: object, **__: object) -> Answer:
        raise NoModelAvailableError("groq: RateLimitError")

    monkeypatch.setattr(agent_module, "ask", no_model)
    with pytest.raises(SystemExit, match="No model could answer. groq: RateLimitError"):
        agent_module.main(["--customer", str(CUSTOMER), "hi"])


def test_agent_carries_on_when_the_policies_cannot_be_searched(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def no_model(_: str) -> PolicyAnswer:
        raise NoModelAvailableError("busy")

    script = Script(monkeypatch, [("policy_answer", {"question": "late?"})], "Try again soon.")
    store = FakeStore(NO_DATABASE)
    reply = Agent(store, FixedRefunds(store), CUSTOMER, no_model).reply("late?", NOW)
    assert (reply.text, reply.sources) == ("Try again soon.", ())
    assert script.results() == ["The policies cannot be searched right now."]


def test_shows_its_progress(monkeypatch: pytest.MonkeyPatch) -> None:
    turns: Any = [("my_orders", {}), ("made_up", {})], "It is late."
    Script(monkeypatch, *turns)
    seen: list[Progress] = []
    reply = make_agent(CUSTOMER).reply("where is it?", NOW, on_progress=seen.append)
    assert seen == [
        *(Progress("text", word) for word in ("Let", "me", "look.")),
        Progress("restart"),  # that was not the answer
        Progress("tool", "my_orders"),
        *(Progress("text", word) for word in ("It", "is", "late.")),
    ]
    Script(monkeypatch, *turns)
    assert reply == make_agent(CUSTOMER).reply("where is it?", NOW)


@pytest.mark.parametrize(
    ("said", "kept"),
    [
        ("You get $6.40 back.", True),
        ("You get $6.40.", True),
        ("You get £5 back.", False),
        ("Your refund is approved!", False),
        ("You get $16.40 back.", False),
        ("You get $6.401 back.", False),
    ],
)
def test_saved_refund_always_has_the_right_amount(
    monkeypatch: pytest.MonkeyPatch, said: str, kept: bool
) -> None:
    Script(monkeypatch, [("request_refund", refund(1002, eggs=1))], said)
    reply = reply_to("refund the eggs")
    assert (reply.text == said) is kept
    assert "$6.40" in reply.text


def test_whole_dollars_may_be_short() -> None:
    assert agent_module.names_amount("You get $13 back", Decimal("13.00"))
    assert not agent_module.names_amount("You get $13.50 back", Decimal("13.00"))


def test_whole_reply_has_a_time_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """The check of the message, each step and each lookup share one limit."""
    seen: list[float | None] = []

    def note(*_: object, **__: object) -> None:
        seen.append(llm._ends.get())

    def policy(question: str) -> PolicyAnswer:
        note()
        return policy_lookup(question)

    script = Script(monkeypatch, [("policy_answer", {"question": "late"})], "You get 10% back.")

    def noted_ask(*given: Any, **named: Any) -> Answer:
        note()
        return script.ask(*given, **named)

    monkeypatch.setattr(agent_module, "check_message", note)
    monkeypatch.setattr(agent_module, "ask", noted_ask)
    settings = cast(Settings, SimpleNamespace(reply_timeout_seconds=60, several_agents=False))
    store = FakeStore(NO_DATABASE)
    Agent(store, FixedRefunds(store), CUSTOMER, policy, settings).reply("late?", NOW)
    assert len(seen) == 4 and None not in seen and len(set(seen)) == 1
    assert llm._ends.get() is None


def test_customers_share_the_policy_memory(monkeypatch: pytest.MonkeyPatch) -> None:
    memories = []
    connection = SimpleNamespace(autocommit=True)

    def answer(*_: object, memory: object) -> PolicyAnswer:
        memories.append(memory)
        return PolicyAnswer(NO_POLICY, None, "fake")

    monkeypatch.setattr(psycopg, "connect", lambda *_, **__: nullcontext())
    monkeypatch.setattr(agent_module, "connect_for_refunds", lambda _: nullcontext(connection))
    monkeypatch.setattr(agent_module, "answer_question", answer)
    settings = cast(Settings, SimpleNamespace(database_readonly_url=""))
    for customer in (1, 2):
        with agent_module.open_agent(settings, customer, FixedNotes()) as agent:
            agent.policy_lookup("late?")
    assert memories == [agent_module.POLICY_MEMORY] * 2


def test_average_use_of_a_reply() -> None:
    result = Result({}, replies=[Use(2, 1000, 1.0), Use(3, 2500, 2.0)])
    assert result.average_use() == "2.5 model calls, 1,750 tokens, 1.5 seconds"


@pytest.mark.parametrize("time", ["7am", "7\u202fam", "7 a.m"])
def test_marking_allows_other_ways_to_write_a_time(time: str) -> None:
    reply = AgentReply(f"It starts at {time}.", (), (), ("fake",))
    assert agent_eval.right_answer(Question("first slot?", [], facts=["7 ?am"]), reply)
