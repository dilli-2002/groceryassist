"""Looks at exactly what would leave the app. test_langfuse.py uses a real Langfuse."""

import json
import uuid
from collections.abc import Callable, Iterator
from typing import Any, cast

import psycopg
import pytest
from openai import OpenAIError
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from evals.agent import CUSTOMER, NOW, FixedOrders, FixedRefunds
from groceryassist import agent as agent_module
from groceryassist import llm, monitoring
from groceryassist.agent import Agent, AgentReply
from groceryassist.config import Settings
from groceryassist.llm import Answer, NoModelAvailableError, ToolCall, count_answers
from groceryassist.policy_answers import PolicyAnswer

URL = "postgresql://user:not-a-real-password@localhost:5432/test"
FIRST, SECOND = "groq/openai/gpt-oss-120b", "groq/qwen/qwen3.8-27b"
MESSAGE = "I am Mei Lin. The eggs in order 1002 were smashed, refund them"
WORDS = ("Mei", "smashed", "eggs", "Eggs", "1002", "6.40", "secret")  # must never be sent


def make_settings(**changes: Any) -> Settings:
    values: dict[str, Any] = {
        "database_url": URL,
        "database_readonly_url": URL,
        "database_refunds_url": URL,
        "database_staff_url": URL,
        "database_chats_url": URL,
        "groq_api_key": "secret-groq-key",
        "llm_models": [FIRST, SECOND],
        # Langfuse reuses the connection of a key it has seen, even a closed one.
        "langfuse_public_key": f"pk-{uuid.uuid4()}",
        "langfuse_secret_key": "secret-langfuse-key",
        "langfuse_url": "http://localhost:9",
    }
    return Settings(_env_file=None, **(values | changes))


def pretend_models(patch: pytest.MonkeyPatch) -> None:
    """The first model always fails. The second looks at a bad order, then refunds."""
    refund = {
        "order_id": 1002,
        "reason": "damaged_item",
        "items": [{"name": "Free range eggs 12 pack", "quantity": 1}],
    }
    turns = iter(
        [
            (ToolCall("1", "order_details", '{"order_id": 1002}'),),
            (ToolCall("2", "request_refund", json.dumps(refund)),),
            (),
        ]
    )

    def ask_model(model: str, *_: object) -> Answer:
        if model == FIRST:
            raise OpenAIError(f"secret: could not answer {MESSAGE}")
        calls = next(turns)
        return Answer("" if calls else "Mei, you get $6.40 back.", model, 1000, 100, 0.1, calls)

    patch.setattr(llm, "ask_model", ask_model)
    patch.setattr(agent_module, "check_message", lambda *_: None)


def ask_for_refund(settings: Settings) -> AgentReply:
    def no_policy(_: str) -> PolicyAnswer:
        raise NoModelAvailableError

    store = FixedOrders(cast(psycopg.Connection, None))
    return Agent(store, FixedRefunds(store), CUSTOMER, no_policy, settings).reply(MESSAGE, NOW)


@pytest.fixture
def sent() -> Iterator[Callable[[], list[ReadableSpan]]]:
    exporter = InMemorySpanExporter()
    assert monitoring.start(make_settings(), exporter)

    def finish() -> list[ReadableSpan]:
        assert monitoring._client
        monitoring._client.flush()
        spans = list(exporter.get_finished_spans())
        assert spans, "nothing was sent, so there is nothing to check"
        return spans

    yield finish
    monitoring.stop()


def test_shows_every_step(
    monkeypatch: pytest.MonkeyPatch, sent: Callable[[], list[ReadableSpan]]
) -> None:
    pretend_models(monkeypatch)
    with monitoring.conversation("chat-7"):
        ask_for_refund(make_settings())
    spans = sorted(sent(), key=lambda one: one.start_time or 0)
    assert [one.name for one in spans] == [
        "reply",
        "check the message",
        *["ask a model"] * 2,
        "order_details",
        *["ask a model"] * 2,
        "request_refund",
        *["ask a model"] * 2,
    ]
    reply = spans[0]
    assert reply.context and reply.parent is None
    for span in spans[1:]:
        assert span.parent and span.parent.span_id == reply.context.span_id
    everything = [one.to_json() for one in spans]
    assert all("chat-7" in one for one in everything)
    assert "request_refund" in everything[0] and "paid" in everything[0]


def test_shows_models_tokens_cost_and_failures(
    monkeypatch: pytest.MonkeyPatch, sent: Callable[[], list[ReadableSpan]]
) -> None:
    pretend_models(monkeypatch)
    ask_for_refund(make_settings())
    failed, worked = [dict(one.attributes or {}) for one in sent() if one.name == "ask a model"][:2]
    assert "ERROR" in failed.values() and "OpenAIError" in failed.values()
    assert FIRST in failed.values()  # so failures can be counted for each model
    text = " ".join(map(str, worked.values()))
    assert SECOND in text
    assert '"input": 1000' in text and '"output": 100' in text
    assert '"total": 0.0012' in text  # 1,000 x $0.80 and 100 x $4, for a million


def test_never_sends_what_people_wrote(
    monkeypatch: pytest.MonkeyPatch, sent: Callable[[], list[ReadableSpan]]
) -> None:
    pretend_models(monkeypatch)
    reply = ask_for_refund(make_settings())
    assert reply.refunds and "6.40" in reply.text  # so there was something to leak
    everything = "".join(one.to_json() for one in sent())
    assert not [word for word in WORDS if word in everything]


def test_an_error_keeps_its_text_to_itself(sent: Callable[[], list[ReadableSpan]]) -> None:
    with pytest.raises(ValueError, match="Mei"), monitoring.step("reply"):
        raise ValueError("Mei wrote this")
    (span,) = sent()
    assert "ValueError" in span.to_json()
    assert "Mei" not in span.to_json()


@pytest.mark.parametrize("missing", ["langfuse_public_key", "langfuse_secret_key"])
def test_works_without_keys(monkeypatch: pytest.MonkeyPatch, missing: str) -> None:
    pretend_models(monkeypatch)
    settings = make_settings(**{missing: None})
    assert not monitoring.start(settings)
    with monitoring.conversation("chat-7"):
        assert ask_for_refund(settings).refunds


def test_works_when_langfuse_is_down(monkeypatch: pytest.MonkeyPatch) -> None:
    pretend_models(monkeypatch)
    settings = make_settings()  # nothing listens on its address
    assert monitoring.start(settings)
    try:
        assert ask_for_refund(settings).refunds
    finally:
        monitoring.stop()


def test_secret_key_is_hidden_from_logs() -> None:
    assert "secret-langfuse-key" in make_settings().secrets


def test_counts_every_answer_and_logs_the_cost(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    pretend_models(monkeypatch)
    with caplog.at_level("INFO"), count_answers() as answers:
        ask_for_refund(make_settings())
    assert [one.model for one in answers] == [SECOND] * 3  # failed calls gave no answer
    (record,) = [one for one in caplog.records if one.message == "replied"]
    details = record.__dict__["details"]
    assert (details["model_calls"], details["cost_if_paid"]) == (3, 0.0036)
