from collections.abc import Iterator

import psycopg
import pytest
from alembic import command
from psycopg.conninfo import make_conninfo

from evals.policy_search import SETS, by_meaning, load_questions, measure
from groceryassist.config import Settings
from groceryassist.policy_search import FOLDER, Section, read_sections, save_sections, search
from tests.database import alembic_config, temporary_database

TEST_DATABASE = "groceryassist_test_policies"


def names(sections: list[Section]) -> list[str]:
    return [f"{section.policy}: {section.heading}" for section in sections]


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
