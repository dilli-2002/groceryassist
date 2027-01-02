"""Shared by the evals: what a score is, and measuring one model within its free limits."""

import argparse
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from groceryassist.config import Settings, get_settings
from groceryassist.llm import NoModelAvailableError

ATTEMPTS = 3
WAIT_SECONDS = 61  # limits per minute are over by then


@dataclass
class Score:
    right: int = 0
    total: int = 0

    def add(self, right: bool) -> None:
        self.right += right
        self.total += 1

    def __str__(self) -> str:
        return f"{self.right}/{self.total}"


@dataclass(frozen=True)
class Use:
    """What one reply needed. Free plans limit both calls and tokens."""

    calls: int
    tokens: int
    seconds: float


@dataclass
class Result:
    scores: dict[str, Score]
    mistakes: list[str] = field(default_factory=list)
    models: set[str] = field(default_factory=set)
    questions: int = 0
    replies: list[Use] = field(default_factory=list)  # only the agent's

    def average_use(self) -> str:
        calls, tokens, seconds = (
            sum(values) / len(self.replies)
            for values in zip(
                *((one.calls, one.tokens, one.seconds) for one in self.replies), strict=True
            )
        )
        return f"{calls:.1f} model calls, {tokens:,.0f} tokens, {seconds:.1f} seconds"


def add_model_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--model", help="use only this model, so a backup cannot hide a failure")
    parser.add_argument(
        "--several-agents", action="store_true", help="a supervisor and specialists answer"
    )
    parser.add_argument("--check-model", help="use this one to check messages before the agent")
    parser.add_argument(
        "--pause", type=float, default=0, help="seconds between questions, for limits per minute"
    )


def settings_for(
    model: str | None, check_model: str | None = None, several_agents: bool = False
) -> Settings:
    settings = get_settings().model_copy(update={"several_agents": several_agents})
    if not model:
        return settings
    changes = {"llm_models": [model], "llm_check_models": [check_model or model]}
    return settings.model_copy(update=changes)


def keep_trying[T](ask: Callable[[], T]) -> T:
    """Wait and ask again if the model is over its limit per minute."""
    for _ in range(ATTEMPTS - 1):
        try:
            return ask()
        except NoModelAvailableError:
            time.sleep(WAIT_SECONDS)
    return ask()
