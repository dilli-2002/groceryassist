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
from pathlib import Path

import psycopg

from evals.models import add_model_options, settings_for
from groceryassist.policy_answers import EXTRA_SEARCHES, PolicyAnswer, answer_question

FOLDER = Path(__file__).parent
NAMES = ["choose", "final", "messy_choose", "messy_final"]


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


def main() -> None:
    parser = argparse.ArgumentParser(description="Measure the policy answers.")
    parser.add_argument("name", nargs="?", choices=NAMES, default="choose")
    parser.add_argument("--extra-searches", type=int, default=EXTRA_SEARCHES)
    add_model_options(parser)
    args = parser.parse_args()
    settings = settings_for(args)
    counts = {True: [0, 0], False: [0, 0]}  # covered by a policy: [right, total]
    seconds = {True: 0.0, False: 0.0}
    models = set()
    with psycopg.connect(str(settings.database_readonly_url), connect_timeout=5) as connection:
        for question in load_questions(args.name):
            started = time.perf_counter()
            answer = answer_question(connection, question.question, settings, args.extra_searches)
            seconds[bool(question.sources)] += time.perf_counter() - started
            time.sleep(args.pause)
            models.add(answer.model)
            problem = problem_with(question, answer)
            count = counts[bool(question.sources)]
            count[0] += problem is None
            count[1] += 1
            if problem:
                print(f"{problem}: {question.question}\n    {answer.text}")
                if answer.source:
                    print(f"    Source: {answer.source.title}")
            for search in answer.searches[1:]:
                print(f"    Searched again: {search}  ({question.question[:40]})")
    print(f"\nQuestions: {args.name}. Extra searches: {args.extra_searches}.")
    print(f"Models: {', '.join(sorted(models))}")
    print(f"Answered correctly when a policy covers it: {counts[True][0]}/{counts[True][1]}")
    print(f"Said there is no policy when none covers it: {counts[False][0]}/{counts[False][1]}")
    for covered, label in [(True, "covered"), (False, "not covered")]:
        print(f"Average seconds, {label}: {seconds[covered] / counts[covered][1]:.1f}")


if __name__ == "__main__":
    main()
