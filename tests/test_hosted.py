"""The live demo's database, tried out on the one in Docker."""

import re
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

import psycopg
import pytest
import yaml
from psycopg import sql

from data_pipeline import hosted
from groceryassist.config import Settings, get_settings
from groceryassist.rules import STORE_TZ
from tests.database import temporary_database

TEST_DATABASE = "groceryassist_test_hosted"
# Users belong to the whole server, so the real ones must not get a new password here.
TEST_USERS = {name: f"{user}_test" for name, user in hosted.USERS.items()}


@pytest.fixture
def owner_url(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    monkeypatch.setattr(hosted, "USERS", TEST_USERS)
    with temporary_database(TEST_DATABASE) as url:
        yield url
        with psycopg.connect(url) as owner:
            for user in TEST_USERS.values():
                owner.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(user)))


def test_passwords_are_long_and_accepted_by_neon() -> None:
    passwords = {hosted.new_password() for _ in range(500)}
    assert len(passwords) == 500
    assert all(re.fullmatch(r"[A-Za-z0-9]{32}", one) for one in passwords)
    assert not any(re.search(r"(.)\1\1", one) for one in passwords)


def test_addresses_keep_everything_but_the_user() -> None:
    owner = "postgresql://owner:old@ep-one-pooler.sydney.example.com/store?sslmode=require"
    url = hosted.address_for(hosted.direct(owner), "reader", "new")
    assert url == "postgresql://reader:new@ep-one.sydney.example.com/store?sslmode=require"


def test_needs_the_owners_address(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hosted, "FILE", tmp_path / "none")
    with pytest.raises(SystemExit, match="Put DATABASE_URL in"):
        hosted.main([])


def test_render_gets_every_setting_but_no_secret() -> None:
    """A setting that is missing there would only show up as a broken live demo."""
    [service] = yaml.safe_load(Path("render.yaml").read_text(encoding="utf-8"))["services"]
    given = {one["key"]: one for one in service["envVars"]}
    needed = {name.upper() for name, one in Settings.model_fields.items() if one.is_required()}
    assert needed <= set(given)
    asked = {name for name, one in given.items() if one.get("sync") is False}
    assert asked == {*hosted.USERS, "GROQ_API_KEY"}
    assert service["plan"] == "free"


@pytest.mark.integration
def test_users_keep_their_passwords_the_second_time(owner_url: str) -> None:
    first = hosted.make_users(owner_url, {})
    assert hosted.make_users(owner_url, first) == first
    assert len({urlsplit(url).password for url in first.values()}) == len(TEST_USERS)
    for name, url in first.items():
        with psycopg.connect(url) as connection:
            assert connection.execute("SELECT current_user").fetchone() == (TEST_USERS[name],)
            assert connection.execute("SHOW statement_timeout").fetchone() == ("5s",)


@pytest.mark.integration
def test_prepares_an_empty_database_with_recent_orders(
    owner_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = tmp_path / ".env.hosted"
    file.write_text(f"DATABASE_URL={owner_url}\n", encoding="utf-8")
    monkeypatch.setattr(hosted, "FILE", file)
    monkeypatch.setattr(hosted, "setup_logging", lambda *_: None)
    monkeypatch.setenv("DATABASE_URL", "replaced")  # so that it is put back afterwards
    try:
        hosted.main([])
        hosted.main(["--refresh"])  # what happens every night
    finally:
        get_settings.cache_clear()

    assert file.stat().st_mode & 0o077 == 0  # nobody else on this computer may read it
    assert {line.split("=")[0] for line in file.read_text().splitlines()[1:]} == {
        "DATABASE_URL",
        *TEST_USERS,
    }
    with psycopg.connect(owner_url) as connection:
        newest = connection.execute("SELECT max(delivered_at) FROM orders").fetchone()
        policies = connection.execute("SELECT count(*) FROM policy_sections").fetchone()
    assert newest and newest[0] > datetime.now(STORE_TZ) - timedelta(hours=48)
    assert policies and policies[0] > 0
