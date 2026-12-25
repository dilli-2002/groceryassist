"""Measure how often a search finds the right policy section.

Run with: uv run python -m evals.policy_search

It compares searching by meaning with ordinary word search, using questions written
the way customers talk. There are two sets of questions:

- choose: used to pick the embedding model and settings
- final: only for the score we report, because scores on the first set look too good
"""

import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import psycopg

from groceryassist.config import get_settings
from groceryassist.policy_search import search

FOLDER = Path(__file__).parent
SETS = ("choose", "final")
LIMIT = 5

Search = Callable[[psycopg.Connection, str], list[str]]


@dataclass(frozen=True)
class Score:
    first: int  # the right section came first
    found: int  # the right section was in the top 5
    total: int
    missed: list[str]


def load_questions(name: str) -> list[tuple[str, list[str]]]:
    path = FOLDER / f"policy_questions_{name}.json"
    rows = json.loads(path.read_text(encoding="utf-8"))
    return [(row["question"], row["answers"]) for row in rows]


def by_meaning(connection: psycopg.Connection, question: str) -> list[str]:
    matches = search(connection, question, LIMIT)
    return [f"{match.section.policy}: {match.section.heading}" for match in matches]


def by_words(connection: psycopg.Connection, question: str) -> list[str]:
    """Postgres full-text search, matching any word in the question."""
    rows = connection.execute(
        """
        WITH words AS (
            SELECT replace(plainto_tsquery('english', %s)::text, '&', '|')::tsquery AS query
        ), sections AS (
            SELECT policy || ': ' || heading AS name,
                   to_tsvector('english', policy || ' ' || heading || ' ' || content) AS document
            FROM policy_sections
        )
        SELECT name FROM sections, words
        WHERE document @@ query
        ORDER BY ts_rank_cd(document, query, 1) DESC, name
        LIMIT %s
        """,
        (question, LIMIT),
    ).fetchall()
    return [name for (name,) in rows]


def measure(connection: psycopg.Connection, find: Search, name: str) -> Score:
    first, hits, missed = 0, 0, []
    questions = load_questions(name)
    for question, answers in questions:
        results = find(connection, question)
        first += bool(results) and results[0] in answers
        if any(result in answers for result in results):
            hits += 1
        else:
            missed.append(question)
    return Score(first, hits, len(questions), missed)


def main() -> None:
    url = str(get_settings().database_readonly_url)
    with psycopg.connect(url, connect_timeout=5) as connection:
        print(f"{'Questions':<10} {'Search':<11} {'Right first':>12} {'In top 5':>10}")
        for name in SETS:
            for label, find in (("by words", by_words), ("by meaning", by_meaning)):
                score = measure(connection, find, name)
                first, found = f"{score.first}/{score.total}", f"{score.found}/{score.total}"
                print(f"{name:<10} {label:<11} {first:>12} {found:>10}")
            for question in score.missed:
                print(f"  missed by meaning: {question}")


if __name__ == "__main__":
    main()
