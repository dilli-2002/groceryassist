"""Send what the agent does to Langfuse: steps, models, tools, time, tokens and cost.

Never what anyone wrote: no messages, replies, search words, customer numbers or error
texts. Without Langfuse keys in the settings, nothing is sent and the app works the same.
"""

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, Literal

from langfuse import Langfuse, propagate_attributes
from langfuse.span_filter import is_langfuse_span
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SpanExporter

from groceryassist.config import Settings

logger = logging.getLogger("groceryassist.monitoring")

Kind = Literal["agent", "generation", "guardrail", "retriever", "span", "tool"]

_client: Langfuse | None = None


def start(settings: Settings, exporter: SpanExporter | None = None) -> bool:
    """Call once, when the app starts. Tests pass an exporter to see what would be sent."""
    global _client
    if not (settings.langfuse_public_key and settings.langfuse_secret_key):
        return False
    _client = Langfuse(
        public_key=settings.langfuse_public_key,
        secret_key=settings.langfuse_secret_key.get_secret_value(),
        base_url=settings.langfuse_url,
        environment=settings.environment,
        # Our own provider and filter, so other libraries cannot add their data to ours.
        # They may record whole messages.
        tracer_provider=TracerProvider(),
        should_export_span=is_langfuse_span,
        span_exporter=exporter,
    )
    logger.info("monitoring is on", extra={"details": {"url": settings.langfuse_url}})
    return True


def stop() -> None:
    """Send what is left, then stop."""
    global _client
    if _client:
        _client.shutdown()
        _client = None


class Step:
    """One thing the agent does. Notes must never hold what a person wrote."""

    def __init__(self, observation: Any = None) -> None:
        self.observation = observation

    def note(self, **details: str | int | list[str] | None) -> None:
        if self.observation:
            self.observation.update(metadata=details)

    def failed(self, error: Exception) -> None:
        # The type only: the text may quote a message.
        if self.observation:
            self.observation.update(level="ERROR", status_message=type(error).__name__)

    def used(self, input_tokens: int, output_tokens: int, cost: float | None) -> None:
        if self.observation:
            self.observation.update(
                usage_details={"input": input_tokens, "output": output_tokens},
                cost_details=None if cost is None else {"total": cost},
            )


@contextmanager
def step(name: str, kind: Kind = "span", model: str | None = None) -> Iterator[Step]:
    """Everything inside belongs to this step, also other steps."""
    if _client is None:
        yield Step()
        return
    problem: Exception | None = None
    with _client.start_as_current_observation(name=name, as_type=kind) as observation:
        one = Step(observation)
        if model:
            observation.update(model=model)
        try:
            yield one
        except Exception as error:
            # Raised again below. In here, the error's text would be recorded as well.
            problem = error
            one.failed(error)
    if problem:
        raise problem


@contextmanager
def conversation(conversation_id: str) -> Iterator[None]:
    """Group the replies of one chat. The id is random, so it does not say who it is."""
    if _client is None:
        yield
        return
    with propagate_attributes(session_id=conversation_id):
        yield
