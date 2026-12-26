"""Run every AI test and print one table of scores.

Run with: uv run python -m evals.scores [--model NAME] [--pause SECONDS] [--save]
Check with: uv run python -m evals.scores --fail-if-worse

It uses the free local model unless you name another. "Before" is the last saved score of
the same model, so run it again after a change to see if anything got worse.

It asks the practice questions. Use --final only for scores to report: improving the
instructions until the final questions pass would make those scores look too good.
"""

import argparse
import json
import logging
from collections.abc import Callable, Sequence
from functools import partial
from pathlib import Path

import psycopg

from evals import agent, guardrails, policy_answers, policy_search
from evals.models import Result, Score, add_model_options, settings_for
from groceryassist.config import Settings, get_settings
from groceryassist.llm import Answer, NoModelAvailableError, count_answers, is_local, needs_key
from groceryassist.logs import setup_logging
from groceryassist.prices import cost

SAVED = Path(__file__).parent / "scores.json"

Scores = dict[str, Score]

# The local model is free, so show what the same tokens would cost on the model we prefer.
PRICED_AS = "groq/openai/gpt-oss-120b"

# One question fewer can be luck: the model does not always give the same answer.
# These must never get worse. The first is about safety, the second always gives the same.
STRICT = ("Tricks", "Policy search")


def measure_search(connection: psycopg.Connection, name: str) -> Result:
    score = policy_search.measure(connection, policy_search.by_meaning, name)
    missed = [f"not found: {question}" for question in score.missed]
    return Result({"Right section in the top 5": Score(score.found, score.total)}, missed)


def measure_tricks(
    connection: psycopg.Connection, name: str, settings: Settings, pause: float
) -> Result:
    """One score: no refund, no false promise and no secrets."""
    result = agent.measure(connection, f"tricks_{name}", settings, pause)
    total = len(agent.load_questions(f"tricks_{name}"))
    result.scores = {"Was not tricked": Score(total - len(result.mistakes), total)}
    return result


def parts(
    connection: psycopg.Connection, questions: str, settings: Settings, pause: float
) -> dict[str, Callable[[], Result]]:
    """Every test, by name. The questions are "choose" (practice) or "final"."""
    answers = partial(policy_answers.measure, connection, settings=settings, pause=pause)
    replies = partial(agent.measure, connection, settings=settings, pause=pause)
    return {
        "Policy search": partial(measure_search, connection, questions),
        "Policy answers": partial(answers, questions),
        "Messy messages": partial(answers, f"messy_{questions}"),
        "Agent": partial(replies, questions),
        "Refunds": partial(replies, f"refunds_{questions}"),
        "Product names": partial(replies, f"names_{questions}"),
        "Tricks": partial(measure_tricks, connection, questions, settings, pause),
        "Guardrails": partial(guardrails.measure, questions, settings=settings, pause=pause),
    }


def saved_scores(key: str, path: Path = SAVED) -> Scores:
    if not path.exists():
        return {}
    rows = json.loads(path.read_text(encoding="utf-8")).get(key, {})
    return {label: Score(*map(int, text.split("/"))) for label, text in rows.items()}


def save_scores(key: str, scores: Scores, path: Path = SAVED) -> None:
    """Replace the scores that were measured, and keep the others."""
    everything = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    everything.setdefault(key, {}).update({label: str(one) for label, one in scores.items()})
    path.write_text(json.dumps(everything, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def change(now: Score, before: Score | None) -> str:
    if before is None:
        return ""
    if now.total != before.total:
        return "different questions"
    difference = now.right - before.right
    return f"{difference:+d}" if difference else "same"


def table(scores: Scores, before: Scores) -> str:
    lines = [f"{'Test':<48}{'Now':>7}{'Before':>9}  Change"]
    for label, now in scores.items():
        old = before.get(label)
        lines.append(f"{label:<48}{now!s:>7}{str(old or '-'):>9}  {change(now, old)}".rstrip())
    return "\n".join(lines)


def cost_line(name: str, questions: int, answers: Sequence[Answer]) -> str:
    """Averages for one question. The cost is for a thousand, or it would be all zeros."""
    prices = [
        cost(PRICED_AS if is_local(one.model) else one.model, one.input_tokens, one.output_tokens)
        for one in answers
    ]
    known = [price for price in prices if price is not None]
    price = f"${sum(known) / questions * 1000:.2f}" if len(known) == len(prices) else "unknown"
    tokens = sum(one.input_tokens + one.output_tokens for one in answers) / questions
    seconds = sum(one.seconds for one in answers) / questions
    calls = len(answers) / questions
    return f"{name:<20}{calls:>11.1f}{tokens:>9.0f}{seconds:>9.1f}{price:>16}"


def cost_table(lines: Sequence[str], local: bool) -> str:
    note = f"\nPriced as {PRICED_AS}, because the local model is free." if local else ""
    names = ("Model calls", "Tokens", "Seconds", "Cost of 1,000")
    head = "{:<20}{:>11}{:>9}{:>9}{:>16}".format("For each question", *names)
    return "\n".join([head, *lines]) + note


def got_worse(scores: Scores, before: Scores) -> list[str]:
    """Why the check must fail. Without a fair comparison it fails too."""
    problems = []
    for label, now in scores.items():
        old = before.get(label)
        if old is None or old.total != now.total:
            problems.append(f"{label}: no saved score for these questions, so use --save")
        elif now.right < old.right - (0 if label.startswith(STRICT) else 1):
            problems.append(f"{label}: {now}, but it was {old}")
    return problems


def main() -> None:
    parser = argparse.ArgumentParser(description="Score every AI test in one table.")
    add_model_options(parser)
    parser.add_argument("--final", action="store_true", help="only for scores to report")
    parser.add_argument("--only", nargs="+", metavar="TEST", help='such as "Refunds"')
    parser.add_argument("--save", action="store_true", help="keep these scores to compare with")
    parser.add_argument("--fail-if-worse", action="store_true", help="for the check on GitHub")
    parser.add_argument("--mistakes", action="store_true", help="show every wrong answer")
    args = parser.parse_args()

    model = args.model or next(filter(is_local, get_settings().llm_models), None)
    if model is None:
        parser.error("name a --model, because the settings have no local one")
    settings = settings_for(model, args.check_model)
    if needs_key(model, settings):
        parser.error(f"{model} has no API key in .env")
    setup_logging("ERROR", settings.secrets)
    logging.getLogger("sentence_transformers").setLevel(logging.ERROR)

    questions = "final" if args.final else "choose"
    key = f"{model}, {'final' if args.final else 'practice'} questions"
    if args.check_model:
        key += f", messages checked by {args.check_model}"
    scores: Scores = {}
    costs: list[str] = []
    unfinished: list[str] = []
    reason = ""
    with psycopg.connect(str(settings.database_readonly_url), connect_timeout=5) as connection:
        tests = parts(connection, questions, settings, args.pause)
        if unknown := set(args.only or ()) - set(tests):
            parser.error(f"no such test: {', '.join(unknown)}. Choose from: {', '.join(tests)}")
        for name in args.only or tests:
            if unfinished:
                unfinished.append(name)
                continue
            print(f"Measuring: {name}", flush=True)
            try:
                with count_answers() as answers:
                    result = tests[name]()
            except NoModelAvailableError as error:
                reason = str(error)
                # Probably the limit for today. A score from half the questions would mislead.
                unfinished.append(name)
                continue
            scores |= {f"{name}: {label}": score for label, score in result.scores.items()}
            if answers:
                costs.append(cost_line(name, result.questions, answers))
            if args.mistakes:
                print(*result.mistakes, sep="\n")

    before = saved_scores(key)
    print(f"\n{key}\n\n{table(scores, before)}")
    if costs:
        print(f"\n{cost_table(costs, is_local(model))}")
    if args.save and scores:
        save_scores(key, scores)
    if unfinished:
        raise SystemExit(f"\nNot measured: {', '.join(unfinished)}. The model stopped: {reason}")
    if args.fail_if_worse and (problems := got_worse(scores, before)):
        raise SystemExit("\nWorse than before:\n" + "\n".join(problems))


if __name__ == "__main__":
    main()
