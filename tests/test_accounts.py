"""Accounts in a real database."""

import sys
from collections.abc import Iterator
from datetime import UTC, datetime

import psycopg
import pytest
from alembic import command
from argon2 import PasswordHasher
from pydantic import PostgresDsn

from groceryassist import accounts
from groceryassist.accounts import Accounts, remove_account, save_account
from groceryassist.chats import connect_for_chats
from groceryassist.config import Settings
from tests.database import add_small_store, alembic_config, temporary_database

TEST_DATABASE = "groceryassist_test_accounts"
MEI = "a@example.com"
PASSWORD = "correct horse battery"  # noqa: S105

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def database_url() -> Iterator[str]:
    with temporary_database(TEST_DATABASE) as url:
        command.upgrade(alembic_config(url), "head")
        yield url


@pytest.fixture
def owner(database_url: str) -> Iterator[psycopg.Connection]:
    with psycopg.connect(database_url, autocommit=True) as connection:
        add_small_store(connection, datetime.now(UTC))
        connection.execute("TRUNCATE accounts")
        yield connection


@pytest.fixture
def settings(owner: psycopg.Connection, database_url: str) -> Settings:
    real = Settings()
    here = str(real.database_chats_url).rsplit("/", 1)[0] + f"/{TEST_DATABASE}"
    return real.model_copy(
        update={"database_chats_url": PostgresDsn(here), "database_url": PostgresDsn(database_url)}
    )


def test_each_person_has_their_own_password(owner: psycopg.Connection, settings: Settings) -> None:
    save_account(owner, " A@Example.com ", PASSWORD, "customer")
    save_account(owner, "sam@example.com", "another long password", "staff")
    check = Accounts(settings).check
    assert check(MEI, PASSWORD) == check("A@EXAMPLE.COM ", PASSWORD) == "customer"
    assert check("sam@example.com", "another long password") == "staff"
    for email, password in [
        (MEI, "another long password"),
        (MEI, PASSWORD.upper()),
        (MEI, ""),
        ("b@example.com", PASSWORD),  # a customer without an account
        ("nobody@example.com", "nobody has this password"),
        ("' OR 1=1 --", PASSWORD),
        ("a\0@example.com", PASSWORD),
    ]:
        assert check(email, password) is None


def test_new_password_replaces_the_old_one(owner: psycopg.Connection, settings: Settings) -> None:
    save_account(owner, MEI, PASSWORD, "customer")
    save_account(owner, MEI, "a newer password", "customer")
    assert Accounts(settings).check(MEI, PASSWORD) is None
    assert Accounts(settings).check(MEI, "a newer password") == "customer"
    assert remove_account(owner, MEI)
    assert Accounts(settings).check(MEI, "a newer password") is None
    assert not remove_account(owner, MEI)


def test_password_itself_is_not_saved(owner: psycopg.Connection) -> None:
    save_account(owner, MEI, PASSWORD, "customer")
    save_account(owner, "b@example.com", PASSWORD, "customer")
    hashes = {one for (one,) in owner.execute("SELECT password_hash FROM accounts")}
    assert len(hashes) == 2  # the same password looks different each time
    assert all(one.startswith("$argon2id$v=19$m=19456,t=2,p=1$") for one in hashes)
    assert PASSWORD not in str(hashes)


def test_unknown_email_takes_the_same_work(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    checked = []

    class Counting:
        def verify(self, password_hash: str, password: str) -> bool:
            checked.append(password_hash)
            return PasswordHasher().verify(password_hash, password)

    monkeypatch.setattr(accounts, "hasher", Counting())
    assert Accounts(settings).check("nobody@example.com", PASSWORD) is None
    assert checked == [accounts.NOBODY]


def test_refuses_bad_accounts(owner: psycopg.Connection) -> None:
    with pytest.raises(ValueError, match="12 characters"):
        save_account(owner, MEI, "too short", "customer")
    with pytest.raises(ValueError, match="No customer"):
        save_account(owner, "nobody@example.com", PASSWORD, "customer")


@pytest.mark.parametrize(
    "query",
    [
        "INSERT INTO accounts VALUES ('x@example.com', 'staff', '$argon2id$')",
        "UPDATE accounts SET role = 'staff'",
        "DELETE FROM accounts",
    ],
)
def test_the_api_cannot_change_accounts(settings: Settings, query: str) -> None:
    with (
        connect_for_chats(settings) as connection,
        pytest.raises(psycopg.errors.InsufficientPrivilege),
    ):
        connection.execute(query)


@pytest.mark.parametrize(
    "url", ["database_readonly_url", "database_refunds_url", "database_staff_url"]
)
def test_other_users_cannot_see_accounts(owner: psycopg.Connection, url: str) -> None:
    here = str(getattr(Settings(), url)).rsplit("/", 1)[0] + f"/{TEST_DATABASE}"
    with psycopg.connect(here) as other, pytest.raises(psycopg.errors.InsufficientPrivilege):
        other.execute("SELECT 1 FROM accounts")


def test_command(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    typed = [PASSWORD, PASSWORD, PASSWORD, "something else", "short", "short"]
    monkeypatch.setattr(accounts, "Settings", lambda: settings)
    monkeypatch.setattr("getpass.getpass", lambda _: typed.pop(0))

    def run(*given: str) -> None:
        monkeypatch.setattr(sys, "argv", ["accounts", *given])
        accounts.main()

    run("sam@example.com", "--staff")
    assert Accounts(settings).check("sam@example.com", PASSWORD) == "staff"
    with pytest.raises(SystemExit, match="different"):
        run(MEI)
    with pytest.raises(SystemExit, match="12 characters"):
        run(MEI)
    run("sam@example.com", "--remove")
    assert Accounts(settings).check("sam@example.com", PASSWORD) is None
    with pytest.raises(SystemExit, match="no such account"):
        run("sam@example.com", "--remove")
    assert PASSWORD not in capsys.readouterr().out
