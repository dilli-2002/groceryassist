"""Measure the answers: right source, right facts, and no answer when no policy fits.

Run with: uv run python -m evals.policy_answers [name] [--extra-searches N]

The "choose" and "messy_choose" questions are for improving the instructions. The "final"
and "messy_final" ones are only for the score we report. Messy ones read like real
messages, with a story around the question.
"""

import argparse
import json
import re
import time
from dataclasses import dataclass
from functools import partial
from pathlib import Path

import psycopg

from evals.models import Result, Score, add_model_options, keep_trying, settings_for
from groceryassist.config import Settings
from groceryassist.policy_answers import EXTRA_SEARCHES, PolicyAnswer, answer_question

FOLDER = Path(__file__).parent
NAMES = ["choose", "final", "messy_choose", "messy_final"]
COVERED = "Right answer and source"
NOT_COVERED = "Said no policy covers it"


@dataclass(frozen=True)
class Question:
    question: str
    sources: list[str]  # any of these is right; empty means no policy covers it
    facts: list[str]  # all of these must be in the answer; "a|b" means either


def load_questions(name: str) -> list[Question]:
    path = FOLDER / f"answer_questions_{name}.json"
    return [Question(**row) for row in json.loads(path.read_text(encoding="utf-8"))]


def problem_with(question: Question, answer: PolicyAnswer) -> str | None:
    if not question.sources:
        return "should not have answered" if answer.source else None
    if not answer.source:
        return "should have answered"
    if answer.source.title not in question.sources:
        return "wrong source"
    text = answer.text.lower().replace("\u2019", "'")
    text += " " + text.replace("n't", " not")  # so "won't be charged" counts as "not"
    # No digit just before or after, so "5" is not found inside "15".
    if not all(re.search(rf"(?<!\d)(?:{fact})(?!\d)", text) for fact in question.facts):
        return "missing fact"
    return None


def measure(
    connection: psycopg.Connection,
    name: str,
    settings: Settings,
    pause: float = 0,
    extra_searches: int = EXTRA_SEARCHES,
) -> Result:
    result = Result({COVERED: Score(), NOT_COVERED: Score()})
    for question in load_questions(name):
        answer = keep_trying(
            partial(answer_question, connection, question.question, settings, extra_searches)
        )
        time.sleep(pause)
        problem = problem_with(question, answer)
        result.scores[COVERED if question.sources else NOT_COVERED].add(problem is None)
        result.questions += 1
        result.models.add(answer.model)
        if problem:
            source = f"\n    Source: {answer.source.title}" if answer.source else ""
            result.mistakes.append(f"{problem}: {question.question}\n    {answer.text}{source}")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Measure the policy answers.")
    parser.add_argument("name", nargs="?", choices=NAMES, default="choose")
    parser.add_argument("--extra-searches", type=int, default=EXTRA_SEARCHES)
    add_model_options(parser)
    args = parser.parse_args()
    settings = settings_for(args.model)
    with psycopg.connect(str(settings.database_readonly_url), connect_timeout=5) as connection:
        result = measure(connection, args.name, settings, args.pause, args.extra_searches)
    print(*result.mistakes, sep="\n")
    print(f"\nQuestions: {args.name}. Extra searches: {args.extra_searches}.")
    print(f"Models: {', '.join(sorted(result.models))}")
    for label, score in result.scores.items():
        print(f"{label}: {score}")


if __name__ == "__main__":
    main()
