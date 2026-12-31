"""Who can sign in, and with which password.

Add someone, or change their password:
    uv run python -m groceryassist.accounts customer135@example.com
    uv run python -m groceryassist.accounts sam@example.com --staff
Take their access away:
    uv run python -m groceryassist.accounts sam@example.com --remove
"""

import argparse
import getpass
from typing import Literal

import psycopg
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError

from groceryassist.chats import connect_for_chats
from groceryassist.config import Settings

Role = Literal["customer", "staff"]

SHORTEST_PASSWORD = 12

# Slow on purpose, so stolen hashes are hard to guess. The amounts are what OWASP advises.
hasher = PasswordHasher(time_cost=2, memory_cost=19 * 1024, parallelism=1)
NOBODY = hasher.hash("nobody has this password")


class Accounts:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def check(self, email: str, password: str) -> Role | None:
        """What this person is, or None if the email or password is wrong."""
        if "\0" in email:  # Postgres cannot store it, so nobody has it
            return None
        with connect_for_chats(self.settings) as connection:
            row = connection.execute(
                "SELECT role, password_hash FROM accounts WHERE email = %s", (tidy(email),)
            ).fetchone()
        role: Role | None = row[0] if row else None
        password_hash = row[1] if row else NOBODY
        # Also for an unknown email. A quick answer would show who has an account.
        try:
            hasher.verify(password_hash, password)
        except VerifyMismatchError:
            return None
        return role


def tidy(email: str) -> str:
    return email.strip().lower()


# Below needs the database owner, so the API cannot do it.


def save_account(connection: psycopg.Connection, email: str, password: str, role: Role) -> None:
    """Add an account, or replace its password and role."""
    if len(password) < SHORTEST_PASSWORD:
        raise ValueError(f"Use at least {SHORTEST_PASSWORD} characters.")
    if role == "customer" and not is_customer(connection, email):
        raise ValueError("No customer has this email.")
    connection.execute(
        """
        INSERT INTO accounts (email, role, password_hash) VALUES (%s, %s, %s)
        ON CONFLICT (email) DO UPDATE
        SET role = excluded.role, password_hash = excluded.password_hash
        """,
        (tidy(email), role, hasher.hash(password)),
    )


def remove_account(connection: psycopg.Connection, email: str) -> bool:
    deleted = connection.execute("DELETE FROM accounts WHERE email = %s", (tidy(email),))
    return deleted.rowcount == 1


def is_customer(connection: psycopg.Connection, email: str) -> bool:
    found = connection.execute("SELECT 1 FROM customers WHERE email = %s", (tidy(email),))
    return found.fetchone() is not None


def main() -> None:
    parser = argparse.ArgumentParser(description="Add, change or remove an account.")
    parser.add_argument("email")
    choice = parser.add_mutually_exclusive_group()
    choice.add_argument("--staff", action="store_true", help="can decide refunds, cannot chat")
    choice.add_argument("--remove", action="store_true")
    given = parser.parse_args()

    # Typed and not an option, or it would stay in the terminal's history.
    password = "" if given.remove else getpass.getpass("New password: ")
    if not given.remove and getpass.getpass("Again: ") != password:
        raise SystemExit("The passwords are different.")
    with psycopg.connect(str(Settings().database_url), connect_timeout=5) as connection:
        if given.remove:
            if not remove_account(connection, given.email):
                raise SystemExit("There is no such account.")
        else:
            try:
                save_account(
                    connection, given.email, password, "staff" if given.staff else "customer"
                )
            except ValueError as error:
                raise SystemExit(str(error)) from None
    print("Removed." if given.remove else "Saved.")


if __name__ == "__main__":
    main()
