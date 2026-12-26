"""Ask an AI model a question. If one model fails, the next one answers.

Check every model with: uv run python -m groceryassist.llm
Ask a question with:    uv run python -m groceryassist.llm "What is a cold start?"
"""

import logging
import os
import sys
import time
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from openai import APIConnectionError, OpenAIError
from pydantic import BaseModel, ValidationError

from groceryassist import monitoring
from groceryassist.config import Settings, get_settings
from groceryassist.logs import setup_logging
from groceryassist.prices import cost

# LiteLLM reads these when it is imported. They stop it from copying .env into the
# environment, and from downloading its price list on every start.
os.environ.setdefault("LITELLM_MODE", "PRODUCTION")
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")

import litellm  # noqa: E402

litellm.telemetry = False
litellm.suppress_debug_info = True  # it prints help text to the screen on errors

logger = logging.getLogger("groceryassist.llm")

Message = dict[str, Any]
# Gets the answer piece by piece. None means: forget the pieces so far.
OnText = Callable[[str | None], None]


@dataclass(frozen=True)
class ToolCall:
    """The model asks us to run a tool. Check the arguments: they can be anything."""

    id: str
    name: str
    arguments: str  # JSON, if the model got it right


@dataclass(frozen=True)
class Answer:
    text: str  # empty only when there are tool calls
    model: str
    input_tokens: int
    output_tokens: int
    seconds: float
    tool_calls: tuple[ToolCall, ...] = ()

    @property
    def cost(self) -> Decimal | None:
        return cost(self.model, self.input_tokens, self.output_tokens)


_counts: ContextVar[tuple[list[Answer], ...]] = ContextVar("counts", default=())


@contextmanager
def count_answers() -> Iterator[list[Answer]]:
    """Collect every model answer given inside, for example to add up the cost."""
    answers: list[Answer] = []
    before = _counts.set((*_counts.get(), answers))
    try:
        yield answers
    finally:
        _counts.reset(before)


def total_cost(answers: Iterable[Answer]) -> Decimal | None:
    """None if any price is unknown, because the total would look too low."""
    costs = [answer.cost for answer in answers]
    known = [one for one in costs if one is not None]
    return sum(known, Decimal(0)) if len(known) == len(costs) else None


_ends: ContextVar[float | None] = ContextVar("ends", default=None)


@contextmanager
def time_limit(seconds: float) -> Iterator[None]:
    """All model calls inside must be ready within this time, together."""
    before = _ends.set(time.monotonic() + seconds)
    try:
        yield
    finally:
        _ends.reset(before)


def seconds_left(settings: Settings) -> float:
    """How long the next model call may take."""
    ends = _ends.get()
    left = settings.llm_timeout_seconds
    return left if ends is None else min(left, ends - time.monotonic())


class NoModelAvailableError(Exception):
    """Every model failed or has no API key, or the time for the reply is over."""


REST_SECONDS = 30
LONGEST_REST = 15 * 60  # a daily limit can ask for hours, but it slowly comes back sooner

# Models that failed in a way that will probably happen again, and until when.
_resting: dict[str, float] = {}


def is_resting(model: str) -> bool:
    return time.monotonic() < _resting.get(model, 0)


def rest_after(model: str, error: Exception) -> None:
    """Busy, broken or slow models rest. A problem with one message is no reason to."""
    status = getattr(error, "status_code", None) or 0
    if not (isinstance(error, APIConnectionError | TooSlowError) or status == 429 or status >= 500):
        return
    seconds = float(REST_SECONDS)
    headers = getattr(error, "litellm_response_headers", None) or {}
    if status == 429:
        try:
            seconds = float(headers.get("retry-after", REST_SECONDS))
        except ValueError:
            pass  # it may also be a date
    _resting[model] = time.monotonic() + min(max(seconds, 0), LONGEST_REST)


def ask(
    messages: list[Message],
    settings: Settings | None = None,
    answer_format: type[BaseModel] | None = None,
    tools: Sequence[dict[str, Any]] = (),
    on_text: OnText | None = None,
) -> Answer:
    """Try each model in the order given by the settings, but resting ones last.

    With an answer_format, the text is JSON that is known to match it.
    With tools, the model may ask for tool calls instead of answering.
    With on_text, the caller also sees the text while the model writes it.
    """
    settings = settings or get_settings()
    problems = []
    for model in sorted(settings.llm_models, key=is_resting):
        if needs_key(model, settings):
            problems.append(f"{model}: no API key")
            continue
        if seconds_left(settings) <= 0:
            problems.append("no time left")
            break
        try:
            with monitoring.step("ask a model", "generation", model) as step:
                answer = ask_model(model, messages, settings, answer_format, tools, on_text)
                price = answer.cost
                step.used(
                    answer.input_tokens,
                    answer.output_tokens,
                    None if price is None else float(price),
                )
        # LiteLLM turns every provider's errors into these, including time limits.
        except (OpenAIError, UnusableAnswerError) as error:
            problems.append(f"{model}: {type(error).__name__}")
            rest_after(model, error)
            if on_text:
                on_text(None)  # it may have failed halfway
            logger.warning("model failed", extra={"details": {"model": model, "error": str(error)}})
            continue
        logger.info(
            "model answered",
            # Never log the messages: customers may write personal details in them.
            extra={
                "details": {
                    "model": model,
                    "seconds": answer.seconds,
                    "input_tokens": answer.input_tokens,
                    "output_tokens": answer.output_tokens,
                }
            },
        )
        for answers in _counts.get():
            answers.append(answer)
        return answer
    raise NoModelAvailableError("; ".join(problems))


class UnusableAnswerError(Exception):
    """The model replied, but with no text or in the wrong format."""


class TooSlowError(UnusableAnswerError):
    """The model was still writing when its time was over."""


def ask_model(
    model: str,
    messages: list[Message],
    settings: Settings,
    answer_format: type[BaseModel] | None = None,
    tools: Sequence[dict[str, Any]] = (),
    on_text: OnText | None = None,
) -> Answer:
    options: dict[str, object] = {}
    if answer_format:
        options["response_format"] = answer_format
    if tools:
        options["tools"] = list(tools)
    if key := api_key(model, settings):
        options["api_key"] = key
    if is_local(model):
        options["api_base"] = settings.ollama_url
        options["temperature"] = 0  # the steadiest answers, but they can still vary a little
        options["keep_alive"] = "30m"  # loading the model again takes 10 seconds or more

    if on_text:
        options["stream"] = True
        options["stream_options"] = {"include_usage": True}

    started = time.perf_counter()
    seconds = seconds_left(settings)
    response = litellm.completion(
        model=model,
        messages=messages,
        timeout=seconds,
        max_retries=0,  # trying the next model is quicker than repeating this one
        **options,
    )
    if on_text:
        response = join_pieces(response, on_text, started + seconds)
    message = response.choices[0].message
    text = message.content or ""
    tool_calls = tuple(
        ToolCall(call.id, call.function.name or "", call.function.arguments or "")
        for call in message.tool_calls or ()
    )
    if not text.strip() and not tool_calls:
        raise UnusableAnswerError("empty answer")
    if answer_format:
        try:
            answer_format.model_validate_json(text)
        except ValidationError:
            # Leave out the details: they quote the answer, which may hold personal data.
            raise UnusableAnswerError("answer in the wrong format") from None
    return Answer(
        text=text.strip(),
        model=model,
        input_tokens=response.usage.prompt_tokens,
        output_tokens=response.usage.completion_tokens,
        seconds=round(time.perf_counter() - started, 2),
        tool_calls=tool_calls,
    )


def join_pieces(pieces: Iterable[Any], on_text: OnText, ends: float) -> Any:
    """Pass on the text while it arrives, then return the same as without streaming."""
    kept = []
    for piece in pieces:
        # The timeout above starts again with every piece, so it cannot stop a slow writer.
        if time.perf_counter() > ends:
            raise TooSlowError("still writing")
        kept.append(piece)
        if piece.choices and (text := piece.choices[0].delta.content):
            on_text(text)
    response = litellm.stream_chunk_builder(kept)
    if response is None:
        raise UnusableAnswerError("empty answer")
    return response


def is_local(model: str) -> bool:
    return model.startswith("ollama")


def api_key(model: str, settings: Settings) -> str | None:
    keys = {"gemini": settings.gemini_api_key, "groq": settings.groq_api_key}
    key = keys.get(model.split("/")[0])
    return key.get_secret_value() if key else None


def needs_key(model: str, settings: Settings) -> bool:
    return not is_local(model) and api_key(model, settings) is None


def check_models(settings: Settings) -> bool:
    """Ask each model by itself, so a backup cannot hide a broken one."""
    all_work = True
    for model in settings.llm_models:
        if needs_key(model, settings):
            result = "no API key in .env"
        else:
            try:
                question = [{"role": "user", "content": "Reply with the word ready."}]
                result = f"works ({ask_model(model, question, settings).seconds:.1f} seconds)"
            except (OpenAIError, UnusableAnswerError) as error:
                result = f"failed: {type(error).__name__}"
        all_work = all_work and result.startswith("works")
        print(f"{model:<32} {result}")
    return all_work


def main() -> None:
    settings = get_settings()
    setup_logging(settings.log_level, settings.secrets)
    logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per request is too much
    logging.getLogger("LiteLLM").setLevel(logging.WARNING)

    question = " ".join(sys.argv[1:])
    if not question:
        raise SystemExit(0 if check_models(settings) else 1)
    try:
        answer = ask([{"role": "user", "content": question}], settings)
    except NoModelAvailableError as error:
        raise SystemExit(f"No model could answer. {error}") from None
    print(f"{answer.text}\n\n({answer.model}, {answer.seconds} seconds)")


if __name__ == "__main__":
    main()
