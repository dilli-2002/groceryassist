"""What the agent remembers between chats."""

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import psycopg
import pytest
from alembic import command
from pydantic import PostgresDsn

from evals.agent import CUSTOMER, NOW, FixedNotes, FixedRefunds, Question, right_notes
from groceryassist import agent as agent_module
from groceryassist.agent import NO_NOTE, Agent
from groceryassist.config import Settings
from groceryassist.notes import LONGEST, MOST_NOTES, Note, Notes, notes_of_customer
from tests.database import alembic_config, temporary_database
from tests.test_agent import NO_DATABASE, FakeStore, Script, policy_lookup

TEST_DATABASE = "groceryassist_test_notes"
VEGETARIAN = ("remember", {"note": "Is  vegetarian\n"})


@pytest.fixture(autouse=True)
def nothing_to_refuse(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(agent_module, "check_message", lambda *_: None)


def agent_with(notes: Notes) -> Agent:
    store = FakeStore(NO_DATABASE)
    return Agent(store, FixedRefunds(store), CUSTOMER, policy_lookup, notes=notes)


def offered(script: Script) -> set[str]:
    return {one["function"]["name"] for one in script.tools[0]}


def test_remembers_in_the_next_chat(monkeypatch: pytest.MonkeyPatch) -> None:
    notes = FixedNotes()
    Script(monkeypatch, [VEGETARIAN], "I'll remember that.")
    reply = agent_with(notes).reply("remember that I am vegetarian", NOW)
    assert reply.remembered == ("Is vegetarian",)  # on one line, so it cannot look like more
    assert reply.text == "I'll remember that."

    script = Script(monkeypatch, "How about spaghetti?")
    agent_with(notes).reply("what can I cook?", NOW)
    assert "- Note 1: Is vegetarian" in script.sent[0][0]["content"]


def test_nothing_is_saved_unless_the_customer_asks(monkeypatch: pytest.MonkeyPatch) -> None:
    """Even if the AI tries."""
    notes = FixedNotes()
    script = Script(monkeypatch, [VEGETARIAN], "Noted.")
    reply = agent_with(notes).reply("I am vegetarian, what can I cook?", NOW)
    assert not {"remember", "forget"} & offered(script)
    assert "no such tool" in script.results()[0]
    assert (notes.all(), reply.remembered) == ([], ())


def test_forgets(monkeypatch: pytest.MonkeyPatch) -> None:
    notes = FixedNotes(["Is vegetarian", "Likes tea"])
    turn = [("forget", {"note_id": 1}), ("forget", {"note_id": 9})]
    script = Script(monkeypatch, turn, "Done.")
    agent_with(notes).reply("forget that I am vegetarian", NOW)
    assert notes.all() == [Note(2, "Likes tea")]
    assert script.results() == ["The note is deleted.", "There is no such note."]


@pytest.mark.parametrize(
    ("note", "answer"),
    [
        ("Call me on 0412 345 678", "Not saved. Contact"),
        ("Write to me@example.com", "Not saved. Contact"),
        ("x" * (LONGEST + 1), "Wrong input"),
        ("", "Wrong input"),
    ],
)
def test_what_is_never_saved(monkeypatch: pytest.MonkeyPatch, note: str, answer: str) -> None:
    notes = FixedNotes()
    script = Script(monkeypatch, [("remember", {"note": note})], "Sorry.")
    agent_with(notes).reply("remember this", NOW)
    assert script.results()[0].startswith(answer)
    assert notes.all() == []


@pytest.mark.parametrize(
    ("said", "corrected"),
    [
        ("Sure, I\u2019ll remember that!", True),
        ("I have noted it.", True),
        ("Order 1003 had bananas.", False),
    ],
)
def test_a_false_promise_is_corrected(
    monkeypatch: pytest.MonkeyPatch, said: str, corrected: bool
) -> None:
    Script(monkeypatch, said)
    reply = agent_with(FixedNotes()).reply("remember I like tea", NOW)
    assert reply.text.endswith(NO_NOTE) is corrected


class BrokenNotes(FixedNotes):
    def all(self) -> list[Note]:
        raise psycopg.OperationalError("secret details")


def test_helps_when_notes_do_not_work(monkeypatch: pytest.MonkeyPatch) -> None:
    script = Script(monkeypatch, "Hello!")
    assert agent_with(BrokenNotes()).reply("remember me?", NOW).text == "Hello!"
    assert "remember" not in offered(script)


def test_marking_notes() -> None:
    notes = FixedNotes(["Likes tea"])
    assert right_notes(Question("?", [], notes=["Likes tea"]), notes)
    assert not right_notes(Question("?", []), notes)
    assert right_notes(Question("?", [], kept=["tea"]), notes)
    assert not right_notes(Question("?", [], kept=[]), notes)


@pytest.fixture(scope="module")
def database_url() -> Iterator[str]:
    with temporary_database(TEST_DATABASE) as url:
        command.upgrade(alembic_config(url), "head")
        yield url


@pytest.fixture
def owner(database_url: str) -> Iterator[psycopg.Connection]:
    with psycopg.connect(database_url, autocommit=True) as connection:
        connection.execute("TRUNCATE notes")
        yield connection


@pytest.fixture
def settings(owner: psycopg.Connection) -> Settings:
    real = Settings()
    here = str(real.database_chats_url).rsplit("/", 1)[0] + f"/{TEST_DATABASE}"
    return real.model_copy(update={"database_chats_url": PostgresDsn(here)})


def texts(notes: Notes) -> list[str]:
    return [one.text for one in notes.all()]


@pytest.mark.integration
def test_notes_belong_to_one_person(settings: Settings) -> None:
    mine, other = notes_of_customer(settings, 1), notes_of_customer(settings, 11)
    assert mine.add("Likes tea") and mine.add("Likes tea") and other.add("Likes tea")
    [note] = mine.all()
    assert not other.delete(note.note_id)
    other.delete_all()
    assert (texts(mine), texts(other)) == (["Likes tea"], [])
    assert mine.delete(note.note_id) and not mine.delete(note.note_id)


@pytest.mark.integration
def test_only_so_many_notes(settings: Settings) -> None:
    notes = notes_of_customer(settings, 1)
    with ThreadPoolExecutor(5) as pool:
        saved = list(pool.map(notes.add, [str(number) for number in range(MOST_NOTES + 5)]))
    assert saved.count(True) == MOST_NOTES == len(notes.all())
    assert notes.add(texts(notes)[0])  # known already, so it only lasts longer
    assert notes_of_customer(settings, 2).add("not full")


@pytest.mark.integration
def test_old_notes_are_deleted(settings: Settings, owner: psycopg.Connection) -> None:
    Notes(settings, "demo a", timedelta(seconds=-1)).add("old")
    assert texts(Notes(settings, "demo a")) == []
    notes_of_customer(settings, 1).add("new")
    assert owner.execute("SELECT note FROM notes").fetchall() == [("new",)]


@pytest.mark.integration
@pytest.mark.parametrize(
    "url", ["database_readonly_url", "database_refunds_url", "database_staff_url"]
)
def test_other_database_users_cannot_see_notes(owner: psycopg.Connection, url: str) -> None:
    here = str(getattr(Settings(), url)).rsplit("/", 1)[0] + f"/{TEST_DATABASE}"
    with psycopg.connect(here) as other, pytest.raises(psycopg.errors.InsufficientPrivilege):
        other.execute("SELECT 1 FROM notes")


@pytest.mark.integration
def test_too_long_a_note_is_refused_by_the_database(settings: Settings) -> None:
    with pytest.raises(psycopg.errors.CheckViolation):
        notes_of_customer(settings, 1).add("x" * (LONGEST + 1))
