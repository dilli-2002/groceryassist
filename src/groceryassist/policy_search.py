"""Find the policy sections closest in meaning to a question.

After changing a policy:  uv run python -m groceryassist.policy_search --index
Search:                   uv run python -m groceryassist.policy_search "my eggs were smashed"
"""

import argparse
import logging
import os
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING

import psycopg
from langchain_text_splitters import MarkdownHeaderTextSplitter
from pgvector import Vector
from pgvector.psycopg import register_vector

from groceryassist.config import get_settings
from groceryassist.logs import log_step, setup_logging

if TYPE_CHECKING:
    from sentence_transformers import SentenceTransformer

logger = logging.getLogger("groceryassist.policy_search")

FOLDER = Path("policies")

# Pinned, because numbers from different models or versions cannot be compared.
# After changing it, index again. A different vector size also needs a migration.
MODEL = "BAAI/bge-base-en-v1.5"
MODEL_REVISION = "a5beb1e3e68b9ab74eb54cfd186867f64f240e1a"
# This model was trained to expect these words before a question, but not before a document.
QUESTION_PREFIX = "Represent this sentence for searching relevant passages: "


@dataclass(frozen=True)
class Section:
    policy: str
    heading: str
    content: str

    @property
    def title(self) -> str:
        return f"{self.policy}: {self.heading}"

    @property
    def text(self) -> str:
        """What gets embedded. The title helps when the content never names its topic."""
        return f"{self.title}\n{self.content}"


@dataclass(frozen=True)
class Match:
    section: Section
    score: float  # 1 means the same meaning; unrelated text is lower


def read_sections(folder: Path = FOLDER) -> list[Section]:
    splitter = MarkdownHeaderTextSplitter([("#", "policy"), ("##", "heading")])
    sections = [
        Section(part.metadata["policy"], part.metadata["heading"], part.page_content)
        for path in sorted(folder.glob("*.md"))
        for part in splitter.split_text(path.read_text(encoding="utf-8"))
    ]
    if not sections:
        raise FileNotFoundError(f"no policies found in {folder}")
    return sections


@lru_cache
def embedding_model() -> "SentenceTransformer":
    os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
    # Imported here because it takes seconds, and most of the app does not need it.
    from sentence_transformers import SentenceTransformer
    from transformers.utils.logging import disable_progress_bar

    disable_progress_bar()  # type: ignore[no-untyped-call]
    try:
        # The saved copy also works without internet.
        return SentenceTransformer(MODEL, revision=MODEL_REVISION, local_files_only=True)
    except OSError:
        logger.info("downloading the embedding model", extra={"details": {"model": MODEL}})
        return SentenceTransformer(MODEL, revision=MODEL_REVISION)


def embed(texts: Sequence[str]) -> list[Vector]:
    vectors = embedding_model().encode(
        list(texts), normalize_embeddings=True, show_progress_bar=False
    )
    return [Vector(vector) for vector in vectors]


def save_sections(connection: psycopg.Connection, sections: Sequence[Section]) -> None:
    """Replace every section, so removed or renamed ones cannot be found any more."""
    vectors = embed([section.text for section in sections])
    register_vector(connection)
    with connection.transaction(), connection.cursor() as cursor:
        cursor.execute("DELETE FROM policy_sections")
        cursor.executemany(
            "INSERT INTO policy_sections (policy, heading, content, embedding) "
            "VALUES (%s, %s, %s, %s)",
            [
                (section.policy, section.heading, section.content, vector)
                for section, vector in zip(sections, vectors, strict=True)
            ],
        )


def search(connection: psycopg.Connection, question: str, limit: int = 5) -> list[Match]:
    [vector] = embed([QUESTION_PREFIX + question])
    register_vector(connection)
    # <=> is cosine distance: 0 means the same direction, so 1 minus it is the score.
    rows = connection.execute(
        """
        SELECT policy, heading, content, 1 - (embedding <=> %(vector)s) AS score
        FROM policy_sections
        ORDER BY embedding <=> %(vector)s, policy, heading
        LIMIT %(limit)s
        """,
        {"vector": vector, "limit": limit},
    ).fetchall()
    return [Match(Section(*row[:3]), row[3]) for row in rows]


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Search the store policies by meaning.")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("question", nargs="?")
    action.add_argument("--index", action="store_true", help="save the policies for searching")
    args = parser.parse_args(argv)
    settings = get_settings()

    if args.index:
        with (
            log_step(logger, "index_policies") as details,
            psycopg.connect(str(settings.database_url), connect_timeout=5) as connection,
        ):
            sections = read_sections()
            save_sections(connection, sections)
            details["sections"] = len(sections)
        return

    with psycopg.connect(str(settings.database_readonly_url), connect_timeout=5) as connection:
        matches = search(connection, args.question)
    if not matches:
        raise SystemExit("Nothing is indexed yet. Run this with --index first.")
    for match in matches:
        print(f"{match.score:.2f}  {match.section.title}")


if __name__ == "__main__":
    setup_logging(get_settings().log_level, get_settings().secrets)
    logging.getLogger("sentence_transformers").setLevel(logging.WARNING)
    main()
