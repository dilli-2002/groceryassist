import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from alembic import command
from huggingface_hub import hf_hub_download
from psycopg.conninfo import make_conninfo
from pydantic import PostgresDsn

from evals.policy_search import SETS, by_meaning, load_questions, measure
from groceryassist import policy_answers, policy_search
from groceryassist.config import Settings
from groceryassist.llm import Answer, NoModelAvailableError
from groceryassist.policy_search import (
    FOLDER,
    MODEL,
    MODEL_FILE,
    MODEL_REVISION,
    Section,
    read_sections,
    save_sections,
    search,
    split_model,
)
from tests.database import alembic_config, temporary_database

TEST_DATABASE = "groceryassist_test_policies"


def names(sections: list[Section]) -> list[str]:
    return [section.title for section in sections]


def test_every_heading_becomes_one_section() -> None:
    sections = read_sections()
    headings = [
        line.removeprefix("## ")
        for path in sorted(FOLDER.glob("*.md"))
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.startswith("## ")
    ]
    assert [section.heading for section in sections] == headings
    assert all(section.content and "#" not in section.content for section in sections)
    assert "Refunds: How long you have to ask" in names(sections)


def test_the_model_file_is_split_once(tmp_path: Path) -> None:
    whole = hf_hub_download(MODEL, MODEL_FILE, revision=MODEL_REVISION)
    folder = tmp_path / "models" / "one"
    first = split_model(whole, folder)
    assert sorted(file.name for file in folder.iterdir()) == ["model.data", "model.onnx"]
    # The numbers must be in their own file, or the app needs 100 MB more memory.
    assert first.stat().st_size < 1_000_000
    assert [path.name for path in folder.parent.iterdir()] == ["one"]  # no unfinished copies
    assert split_model("not used again", folder) == first


def test_onnx_runtime_cannot_report_its_use() -> None:
    """The setting only works when it is there before ONNX Runtime is imported."""
    code = (
        "import os, sys, groceryassist.policy_search; "
        "print(os.environ.get('ORT_DISABLE_TELEMETRY'), 'onnxruntime' in sys.modules)"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert done.stdout.split() == ["1", "False"]


def test_expected_answers_exist() -> None:
    """A renamed heading must not quietly turn a question into a guaranteed miss."""
    expected = {
        answer for name in SETS for _, answers in load_questions(name) for answer in answers
    }
    assert expected <= set(names(read_sections()))


@pytest.fixture(scope="module")
def database_url() -> Iterator[str]:
    with temporary_database(TEST_DATABASE) as url:
        command.upgrade(alembic_config(url), "head")
        yield url


@pytest.fixture
def owner(database_url: str) -> Iterator[psycopg.Connection]:
    with psycopg.connect(database_url) as connection:
        save_sections(connection, read_sections())
        connection.commit()
        yield connection
        connection.rollback()


@pytest.fixture
def readonly(owner: psycopg.Connection) -> Iterator[psycopg.Connection]:
    conninfo = make_conninfo(str(Settings().database_readonly_url), dbname=TEST_DATABASE)
    with psycopg.connect(conninfo) as connection:
        yield connection


@pytest.mark.integration
def test_search_finds_the_closest_sections_first(readonly: psycopg.Connection) -> None:
    matches = search(readonly, "How long do I have to ask for a refund?")

    assert matches[0].section.heading == "How long you have to ask"
    assert "48 hours" in matches[0].section.content
    assert len(matches) == 5
    scores = [match.score for match in matches]
    assert scores == sorted(scores, reverse=True)
    assert 0 < scores[0] <= 1


@pytest.mark.integration
def test_indexing_again_removes_old_sections(owner: psycopg.Connection) -> None:
    save_sections(owner, [Section("Refunds", "New rule", "Refunds take one day.")])
    assert names([match.section for match in search(owner, "refund")]) == ["Refunds: New rule"]


@pytest.mark.integration
def test_failed_indexing_keeps_the_old_sections(owner: psycopg.Connection) -> None:
    same_twice = [Section("Refunds", "New rule", "Refunds take one day.")] * 2
    with pytest.raises(psycopg.errors.UniqueViolation):
        save_sections(owner, same_twice)
    rows = owner.execute("SELECT count(*) FROM policy_sections").fetchone()
    assert rows == (len(read_sections()),)


@pytest.mark.integration
def test_the_agents_user_cannot_change_policies(readonly: psycopg.Connection) -> None:
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        readonly.execute("DELETE FROM policy_sections")


@pytest.mark.integration
@pytest.mark.parametrize("name", SETS)
def test_search_quality_does_not_drop(readonly: psycopg.Connection, name: str) -> None:
    score = measure(readonly, by_meaning, name)
    assert score.found >= score.total * 0.85, score.missed


@pytest.mark.integration
def test_command_line(
    owner: psycopg.Connection, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    real = Settings()
    urls = {
        name: PostgresDsn(str(getattr(real, name)).rsplit("/", 1)[0] + f"/{TEST_DATABASE}")
        for name in ("database_url", "database_readonly_url")
    }
    settings = real.model_copy(update=urls)
    for module in (policy_search, policy_answers):
        monkeypatch.setattr(module, "get_settings", lambda: settings)
    monkeypatch.setattr(policy_answers, "setup_logging", lambda *_: None)
    monkeypatch.setattr(sys, "argv", ["policy_answers", "my eggs were smashed"])

    owner.execute("DELETE FROM policy_sections")
    owner.commit()
    with pytest.raises(SystemExit, match="Nothing is indexed yet"):
        policy_search.main(["my eggs were smashed"])
    with pytest.raises(SystemExit, match="Nothing is indexed yet"):
        policy_answers.main()

    policy_search.main(["--index"])
    policy_search.main(["my eggs were smashed"])
    best = capsys.readouterr().out.splitlines()[:2]
    assert any("Damaged items" in line for line in best)

    def answer(*_: object) -> Answer:
        title = "Refunds: How long you have to ask"
        reply = policy_answers.Reply(answer="Within 48 hours.", source=title)
        return Answer(reply.model_dump_json(), "fake", 1, 1, 0.1)

    def no_model(*_: object) -> Answer:
        raise NoModelAvailableError("busy")

    monkeypatch.setattr(policy_answers, "ask", answer)
    monkeypatch.setattr(sys, "argv", ["policy_answers", "how long do I have to ask for a refund?"])
    policy_answers.main()
    expected = "Within 48 hours.\nSource: Refunds: How long you have to ask\n"
    assert capsys.readouterr().out == expected
    monkeypatch.setattr(policy_answers, "ask", no_model)
    with pytest.raises(SystemExit, match="No model could answer"):
        policy_answers.main()
    monkeypatch.setattr(sys, "argv", ["policy_answers"])
    with pytest.raises(SystemExit, match="Add a question"):
        policy_answers.main()
