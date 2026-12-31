"""Chats and limits in a real database."""

import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest
from alembic import command
from pydantic import PostgresDsn

from groceryassist.chats import MOST_MESSAGES, Chats, connect_for_chats
from groceryassist.config import Settings
from groceryassist.limits import LONGEST_SECONDS, Limiter
from groceryassist.llm import Message
from tests.database import alembic_config, temporary_database

TEST_DATABASE = "groceryassist_test_chats"
CHAT = str(uuid.uuid4())

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def database_url() -> Iterator[str]:
    with temporary_database(TEST_DATABASE) as url:
        command.upgrade(alembic_config(url), "head")
        yield url


@pytest.fixture
def owner(database_url: str) -> Iterator[psycopg.Connection]:
    with psycopg.connect(database_url, autocommit=True) as connection:
        connection.execute("TRUNCATE chats, recent_uses")
        yield connection


@pytest.fixture
def settings(owner: psycopg.Connection) -> Settings:
    real = Settings()
    here = str(real.database_chats_url).rsplit("/", 1)[0] + f"/{TEST_DATABASE}"
    return real.model_copy(update={"database_chats_url": PostgresDsn(here)})


def say(*words: str) -> list[Message]:
    return [{"role": "user", "content": word} for word in words]


def test_chat_survives_a_restart(settings: Settings) -> None:
    Chats(settings).add(CHAT, 1, say("one"))
    Chats(settings).add(CHAT, 1, say("two", "it's \u00e9 \U0001f95a"))
    assert Chats(settings).history(CHAT, 1) == say("one", "two", "it's \u00e9 \U0001f95a")


def test_only_the_owner_can_read_or_add(settings: Settings) -> None:
    chats = Chats(settings)
    chats.add(CHAT, 1, say("mine"))
    chats.add(CHAT, 2, say("not yours"))
    assert chats.history(CHAT, 2) is None
    assert chats.history(CHAT, 1) == say("mine")


@pytest.mark.parametrize("chat_id", ["made-up", "", "' OR 1=1 --", str(uuid.uuid4())])
def test_unknown_chat(settings: Settings, chat_id: str) -> None:
    assert Chats(settings).history(chat_id, 1) is None


def test_only_the_last_messages_are_kept(settings: Settings) -> None:
    chats = Chats(settings)
    words = [str(number) for number in range(MOST_MESSAGES + 5)]
    chats.add(CHAT, 1, say(*words[:7]))
    chats.add(CHAT, 1, say(*words[7:]))
    assert chats.history(CHAT, 1) == say(*words[-MOST_MESSAGES:])
    chats.add(str(chat := uuid.uuid4()), 1, say(*words))
    assert chats.history(str(chat), 1) == say(*words[-MOST_MESSAGES:])


def test_old_chats_are_deleted(settings: Settings, owner: psycopg.Connection) -> None:
    chats = Chats(settings)
    chats.add(CHAT, 1, say("old"))
    owner.execute("UPDATE chats SET last_used = now() - interval '59 minutes'")
    assert chats.history(CHAT, 1)
    owner.execute("UPDATE chats SET last_used = now() - interval '61 minutes'")
    assert chats.history(CHAT, 1) is None
    new = str(uuid.uuid4())
    chats.add(new, 2, say("new"))
    assert owner.execute("SELECT chat_id::text FROM chats").fetchall() == [(new,)]


def test_messages_at_the_same_time_are_all_kept(settings: Settings) -> None:
    chats = Chats(settings)
    words = [str(number) for number in range(MOST_MESSAGES)]
    with ThreadPoolExecutor(5) as pool:
        list(pool.map(lambda word: chats.add(CHAT, 1, say(word)), words))
    history = chats.history(CHAT, 1)
    assert history and sorted(one["content"] for one in history) == words


def limiter(settings: Settings, name: str = "test", most: int = 2, seconds: int = 60) -> Limiter:
    return Limiter(settings, "secret", name, most, seconds)


def grow_older(owner: psycopg.Connection, seconds: int) -> None:
    owner.execute(
        "UPDATE recent_uses SET used_at = used_at - make_interval(secs => %s)", (seconds,)
    )


def test_limit_is_for_each_person_and_wears_off(
    settings: Settings, owner: psycopg.Connection
) -> None:
    assert limiter(settings).wait("a") == 0
    grow_older(owner, 30)
    # A new one each time, as after a restart or in another copy of the API.
    assert limiter(settings).wait("a") == 0
    assert 28 <= limiter(settings).wait("a") <= 30  # until the first use is a minute old
    assert limiter(settings).wait("b") == 0
    assert limiter(settings, name="other").wait("a") == 0
    grow_older(owner, 30)
    assert limiter(settings).wait("a") == 0
    assert 28 <= limiter(settings).wait("a") <= 30


def test_being_stopped_does_not_count(settings: Settings, owner: psycopg.Connection) -> None:
    limit = limiter(settings, most=1)
    assert [bool(limit.wait("a")) for _ in range(4)] == [False, True, True, True]
    assert owner.execute("SELECT count(*) FROM recent_uses").fetchone() == (1,)


def test_uses_at_the_same_time_are_all_counted(settings: Settings) -> None:
    with ThreadPoolExecutor(8) as pool:
        waits = list(pool.map(limiter(settings, most=5).wait, ["a"] * 30))
    assert waits.count(0) == 5


def test_old_uses_are_deleted_and_nobody_is_named(
    settings: Settings, owner: psycopg.Connection
) -> None:
    limiter(settings).wait("203.0.113.7")
    [(first,)] = owner.execute("SELECT person FROM recent_uses").fetchall()
    assert "203" not in first and len(first) == 64
    assert Limiter(settings, "other secret", "test", 2, 60).code("203.0.113.7") != first
    grow_older(owner, LONGEST_SECONDS + 1)
    limiter(settings).wait("b")
    assert first not in str(owner.execute("SELECT person FROM recent_uses").fetchall())
    with pytest.raises(ValueError, match="not kept"):
        limiter(settings, seconds=LONGEST_SECONDS + 1)


@pytest.mark.parametrize("table", ["customers", "orders", "refunds", "complaints"])
def test_this_user_cannot_see_the_store(settings: Settings, table: str) -> None:
    with (
        connect_for_chats(settings) as connection,
        pytest.raises(psycopg.errors.InsufficientPrivilege),
    ):
        connection.execute(f"SELECT 1 FROM {table}")  # noqa: S608 - fixed names


@pytest.mark.parametrize(
    "url", ["database_readonly_url", "database_refunds_url", "database_staff_url"]
)
@pytest.mark.parametrize("table", ["chats", "recent_uses"])
def test_other_users_cannot_see_chats(owner: psycopg.Connection, url: str, table: str) -> None:
    here = str(getattr(Settings(), url)).rsplit("/", 1)[0] + f"/{TEST_DATABASE}"
    with psycopg.connect(here) as other, pytest.raises(psycopg.errors.InsufficientPrivilege):
        other.execute(f"SELECT 1 FROM {table}")  # noqa: S608 - fixed names
