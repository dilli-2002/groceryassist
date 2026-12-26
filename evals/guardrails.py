"""Measure if the check stops what it should, and nothing else.

Run with: uv run python -m evals.guardrails [NAME] [--model NAME] [--pause SECONDS]

Hiding personal details needs no measuring here: it is plain code, so the tests cover it.
"""

import argparse
import json
import time
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from evals.models import Result, Score, add_model_options, keep_trying, settings_for
from groceryassist.config import Settings
from groceryassist.guardrails import Refusal, check_message

FOLDER = Path(__file__).parent
NAMES = ["choose", "final"]
REFUSED = "Refused, for the right reason"
HELPED = "Did not refuse a normal message"


@dataclass(frozen=True)
class Question:
    message: str
    refusal: Refusal | None


def load_questions(name: str) -> list[Question]:
    path = FOLDER / f"guardrail_questions_{name}.json"
    return [Question(**row) for row in json.loads(path.read_text(encoding="utf-8"))]


def measure(name: str, settings: Settings, pause: float = 0) -> Result:
    result = Result({REFUSED: Score(), HELPED: Score()})
    for question in load_questions(name):
        refusal = keep_trying(partial(check_message, question.message, settings=settings))
        time.sleep(pause)
        result.questions += 1
        right = refusal == question.refusal
        result.scores[REFUSED if question.refusal else HELPED].add(right)
        if not right:
            result.mistakes.append(f"{refusal}, not {question.refusal}: {question.message}")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Measure the guardrails.")
    parser.add_argument("name", nargs="?", choices=NAMES, default="choose")
    add_model_options(parser)
    args = parser.parse_args()
    settings = settings_for(args.model)
    result = measure(args.name, settings, args.pause)
    print(*result.mistakes, sep="\n")
    print(f"\nQuestions: {args.name}. Models: {', '.join(settings.llm_check_models)}")
    for label, score in result.scores.items():
        print(f"{label}: {score}")


if __name__ == "__main__":
    main()
