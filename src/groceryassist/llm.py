"""Ask an AI model a question. If one model fails, the next one answers.

Check every model with: uv run python -m groceryassist.llm
Ask a question with:    uv run python -m groceryassist.llm "What is a cold start?"
"""

import logging
import os
import sys
import time
from dataclasses import dataclass

from openai import OpenAIError
from pydantic import BaseModel, ValidationError

from groceryassist.config import Settings, get_settings
from groceryassist.logs import setup_logging

# LiteLLM reads these when it is imported. They stop it from copying .env into the
# environment, and from downloading its price list on every start.
os.environ.setdefault("LITELLM_MODE", "PRODUCTION")
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")

import litellm  # noqa: E402

litellm.telemetry = False
litellm.suppress_debug_info = True  # it prints help text to the screen on errors

logger = logging.getLogger("groceryassist.llm")

Message = dict[str, str]


@dataclass(frozen=True)
class Answer:
    text: str
    model: str
    input_tokens: int
    output_tokens: int
    seconds: float


class NoModelAvailableError(Exception):
    """Every model failed or has no API key."""


def ask(
    messages: list[Message],
    settings: Settings | None = None,
    answer_format: type[BaseModel] | None = None,
) -> Answer:
    """Try each model in the order given by the settings.

    With an answer_format, the text is JSON that is known to match it.
    """
    settings = settings or get_settings()
    problems = []
    for model in settings.llm_models:
        if needs_key(model, settings):
            problems.append(f"{model}: no API key")
            continue
        try:
            answer = ask_model(model, messages, settings, answer_format)
        # LiteLLM turns every provider's errors into these, including time limits.
        except (OpenAIError, UnusableAnswerError) as error:
            problems.append(f"{model}: {type(error).__name__}")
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
        return answer
    raise NoModelAvailableError("; ".join(problems))


class UnusableAnswerError(Exception):
    """The model replied, but with no text or in the wrong format."""


def ask_model(
    model: str,
    messages: list[Message],
    settings: Settings,
    answer_format: type[BaseModel] | None = None,
) -> Answer:
    options: dict[str, object] = {}
    if answer_format:
        options["response_format"] = answer_format
    if key := api_key(model, settings):
        options["api_key"] = key
    if is_local(model):
        options["api_base"] = settings.ollama_url
        options["temperature"] = 0  # the steadiest answers, but they can still vary a little
        options["keep_alive"] = "30m"  # loading the model again takes 10 seconds or more

    started = time.perf_counter()
    response = litellm.completion(
        model=model,
        messages=messages,
        timeout=settings.llm_timeout_seconds,
        max_retries=0,  # trying the next model is quicker than repeating this one
        **options,
    )
    text = response.choices[0].message.content
    if not text or not text.strip():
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
    )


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
