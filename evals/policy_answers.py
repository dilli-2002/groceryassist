"""Measure the answers: right source, right facts, and no answer when no policy fits.

Run with: uv run python -m evals.policy_answers [choose|final]

The "choose" questions are for improving the instructions. The "final" ones are only
for the score we report.
"""

import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

import psycopg

from groceryassist.config import get_settings
from groceryassist.policy_answers import PolicyAnswer, answer_question

FOLDER = Path(__file__).parent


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
    # No digit just before or after, so "5" is not found inside "15".
    if not all(re.search(rf"(?<!\d)(?:{fact})(?!\d)", text) for fact in question.facts):
        return "missing fact"
    return None


def main() -> None:
    name = sys.argv[1] if len(sys.argv) > 1 else "choose"
    settings = get_settings()
    counts = {True: [0, 0], False: [0, 0]}  # covered by a policy: [right, total]
    models = set()
    with psycopg.connect(str(settings.database_readonly_url), connect_timeout=5) as connection:
        for question in load_questions(name):
            answer = answer_question(connection, question.question, settings)
            models.add(answer.model)
            problem = problem_with(question, answer)
            count = counts[bool(question.sources)]
            count[0] += problem is None
            count[1] += 1
            if problem:
                print(f"{problem}: {question.question}\n    {answer.text}")
                if answer.source:
                    print(f"    Source: {answer.source.title}")
    print(f"\nQuestions: {name}. Models: {', '.join(sorted(models))}")
    print(f"Answered correctly when a policy covers it: {counts[True][0]}/{counts[True][1]}")
    print(f"Said there is no policy when none covers it: {counts[False][0]}/{counts[False][1]}")


if __name__ == "__main__":
    main()
