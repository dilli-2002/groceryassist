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
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

import numpy as np
import psycopg
from langchain_text_splitters import MarkdownHeaderTextSplitter
from pgvector import Vector
from pgvector.psycopg import register_vector

from groceryassist.config import get_settings
from groceryassist.logs import log_step, setup_logging

if TYPE_CHECKING:
    from onnxruntime import SessionOptions

logger = logging.getLogger("groceryassist.policy_search")

# ONNX Runtime reports its use to Microsoft, unless this is set before it is imported.
os.environ["ORT_DISABLE_TELEMETRY"] = "1"

FOLDER = Path("policies")

# Pinned, because numbers from different models or versions cannot be compared.
# After changing it, index again. A different vector size also needs a migration.
# This is BAAI/bge-base-en-v1.5 with its numbers rounded to 8 bits, which is 4 times smaller.
MODEL = "Xenova/bge-base-en-v1.5"
MODEL_REVISION = "4d6cd88e18e51a5e020c2c305726d76ada9c03cf"
MODEL_FILE = "onnx/model_int8.onnx"
MOST_TOKENS = 512  # it cannot read more, and the longest policy section is far shorter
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


def model_options() -> "SessionOptions":
    # Imported here because most of the app does not need it.
    from onnxruntime import SessionOptions

    options = SessionOptions()
    options.intra_op_num_threads = 1  # questions are short, and small servers have one core
    # These keep extra copies in memory to save a few milliseconds.
    options.enable_cpu_mem_arena = False
    options.enable_mem_pattern = False
    options.add_session_config_entry("session.disable_prepacking", "1")
    return options


def split_model(model_file: str, folder: Path) -> Path:
    """Save the model's numbers in a file of their own, once.

    Then the system reads them from the disk when needed, and can drop them when memory is
    short. Otherwise the app holds its own copy, about 100 MB.
    """
    from onnxruntime import GraphOptimizationLevel, InferenceSession

    if not folder.exists():
        folder.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=folder.parent) as temporary:
            unfinished = Path(temporary) / "model"
            unfinished.mkdir()
            options = model_options()
            options.graph_optimization_level = GraphOptimizationLevel.ORT_DISABLE_ALL
            options.optimized_model_filepath = str(unfinished / "model.onnx")
            for name, value in (("file_name", "model.data"), ("min_size_in_bytes", "1024")):
                key = f"session.optimized_model_external_initializers_{name}"
                options.add_session_config_entry(key, value)
            InferenceSession(model_file, options, providers=["CPUExecutionProvider"])
            try:
                unfinished.rename(folder)  # all or nothing, if the app stops halfway
            except OSError:
                if not folder.exists():  # otherwise another process was first
                    raise
    return folder / "model.onnx"


class EmbeddingModel:
    """Turns text into numbers that are close together when the meaning is close.

    It runs on ONNX Runtime, because PyTorch needs several times more memory.
    """

    def __init__(self, model_file: Path, words_file: str) -> None:
        from onnxruntime import InferenceSession
        from tokenizers import Tokenizer

        self.session = InferenceSession(
            model_file, model_options(), providers=["CPUExecutionProvider"]
        )
        self.words = Tokenizer.from_file(words_file)
        self.words.enable_truncation(MOST_TOKENS)

    def embed(self, text: str) -> Vector:
        tokens = self.words.encode(text)
        inputs = {
            "input_ids": tokens.ids,
            "attention_mask": tokens.attention_mask,
            "token_type_ids": tokens.type_ids,
        }
        [output] = self.session.run(
            None, {name: np.array([ids], dtype=np.int64) for name, ids in inputs.items()}
        )
        # This model puts the meaning of the whole text in the first token.
        meaning = np.asarray(output)[0, 0]
        return Vector(meaning / np.linalg.norm(meaning))


@lru_cache
def embedding_model() -> EmbeddingModel:
    os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
    from huggingface_hub import hf_hub_download
    from huggingface_hub.constants import HF_HOME
    from huggingface_hub.errors import LocalEntryNotFoundError

    def load(saved: bool) -> EmbeddingModel:
        model_file, words_file = (
            hf_hub_download(MODEL, name, revision=MODEL_REVISION, local_files_only=saved)
            for name in (MODEL_FILE, "tokenizer.json")
        )
        folder = Path(HF_HOME) / "groceryassist" / MODEL_REVISION
        return EmbeddingModel(split_model(model_file, folder), words_file)

    try:
        return load(saved=True)  # also works without internet
    except LocalEntryNotFoundError:
        logger.info("downloading the embedding model", extra={"details": {"model": MODEL}})
        return load(saved=False)


def embed(texts: Sequence[str]) -> list[Vector]:
    model = embedding_model()
    return [model.embed(text) for text in texts]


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
    main()
