"""Prepare the database of the live demo, which is not on this computer.

Once, with the owner's address in .env.hosted:  uv run python -m data_pipeline.hosted
Every day, by GitHub:                           python -m data_pipeline.hosted --refresh

Both replace the store with new made-up orders, so visitors always find a recent one.
"""

import argparse
import os
import secrets
import string
from collections.abc import Mapping, Sequence
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import unquote, urlsplit

import psycopg
from alembic import command
from alembic.config import Config
from dotenv import dotenv_values
from psycopg import sql

from data_pipeline import generate, load
from groceryassist import policy_search
from groceryassist.config import Settings, get_settings
from groceryassist.logs import setup_logging
from groceryassist.rules import STORE_TZ

FILE = Path(".env.hosted")
# The limited users that db/init makes for the database on our own computer.
USERS = {
    "DATABASE_READONLY_URL": "groceryassist_readonly",
    "DATABASE_REFUNDS_URL": "groceryassist_refunds",
    "DATABASE_STAFF_URL": "groceryassist_staff",
    "DATABASE_CHATS_URL": "groceryassist_chats",
}


def new_password() -> str:
    """Neon refuses passwords with one character three times in a row."""
    while True:
        found = "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(32))
        if not any(one * 3 in found for one in found):
            return found


def direct(url: str) -> str:
    """Neon's shared connections do not keep settings such as our time limits."""
    return url.replace("-pooler.", ".", 1)


def address_for(owner_url: str, user: str, password: str) -> str:
    parts = urlsplit(owner_url)
    place = parts.netloc.rpartition("@")[2]
    return parts._replace(netloc=f"{user}:{password}@{place}").geturl()


def make_users(owner_url: str, known: Mapping[str, str | None]) -> dict[str, str]:
    """Create the limited users and give their addresses. Known passwords stay the same."""
    urls = {}
    with psycopg.connect(owner_url, connect_timeout=15) as connection:
        for name, user in USERS.items():
            password = unquote(urlsplit(known.get(name) or "").password or "") or new_password()
            exists = connection.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (user,))
            action = "ALTER" if exists.fetchone() else "CREATE"
            connection.execute(
                sql.SQL("{} ROLE {} LOGIN PASSWORD {}").format(
                    sql.SQL(action), sql.Identifier(user), sql.Literal(password)
                )
            )
            connection.execute(
                sql.SQL("ALTER ROLE {} SET statement_timeout = '5s'").format(sql.Identifier(user))
            )
            urls[name] = address_for(owner_url, user, password)
    return urls


def save(path: Path, values: Mapping[str, str]) -> None:
    text = "# For Render. Keep this file private.\n"
    text += "".join(f"{name}={value}\n" for name, value in values.items())
    path.touch()
    path.chmod(0o600)  # nobody else on this computer may read it
    path.write_text(text, encoding="utf-8")


def refresh() -> None:
    """Create missing tables, then replace the store and the searchable policies."""
    command.upgrade(Config(toml_file="pyproject.toml"), "head")
    today = datetime.now(STORE_TZ).date()
    with TemporaryDirectory() as folder:
        generate.main(["--as-of", today.isoformat(), "--out", folder])
        load.main(["--from", folder])
    policy_search.main(["--index"])


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Prepare the database of the live demo.")
    parser.add_argument("--refresh", action="store_true", help="only replace the data")
    if not parser.parse_args(argv).refresh:
        known = dotenv_values(FILE, interpolate=False)
        if not known.get("DATABASE_URL"):
            raise SystemExit(f"Put DATABASE_URL in {FILE} first. See docs/setup.md, step 18.")
        owner_url = direct(known["DATABASE_URL"] or "")
        # Before anything else, so a mistake below cannot lose the new passwords.
        save(FILE, {"DATABASE_URL": owner_url, **make_users(owner_url, known)})
        os.environ["DATABASE_URL"] = owner_url
        get_settings.cache_clear()
    setup_logging(Settings().log_level, Settings().secrets)
    refresh()


if __name__ == "__main__":
    main()
