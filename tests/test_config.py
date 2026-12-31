"""Tests for the application settings."""

import pytest
from pydantic import ValidationError

from groceryassist.config import Settings

DATABASE_URL = "postgresql://user:not-a-real-password@localhost:5432/test"


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Give every test the same settings, whatever is set on this machine."""
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    monkeypatch.delenv("LOG_LEVEL", raising=False)
    monkeypatch.setenv("DATABASE_URL", DATABASE_URL)
    monkeypatch.setenv("DATABASE_READONLY_URL", DATABASE_URL)
    monkeypatch.setenv("DATABASE_REFUNDS_URL", DATABASE_URL)
    monkeypatch.setenv("DATABASE_STAFF_URL", DATABASE_URL)
    monkeypatch.setenv("DATABASE_CHATS_URL", DATABASE_URL)


def test_defaults_are_used() -> None:
    settings = Settings()

    assert settings.environment == "local"
    assert settings.log_level == "INFO"


def test_values_come_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")

    assert Settings().log_level == "DEBUG"


def test_missing_database_url_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_URL")

    with pytest.raises(ValidationError, match="database_url"):
        Settings()


def test_unknown_environment_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ENVIRONMENT", "moon")

    with pytest.raises(ValidationError, match="environment"):
        Settings()


def test_unknown_log_level_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOG_LEVEL", "LOUD")

    with pytest.raises(ValidationError, match="log_level"):
        Settings()


def test_password_is_hidden(monkeypatch: pytest.MonkeyPatch) -> None:
    assert "not-a-real-password" not in repr(Settings())

    monkeypatch.setenv("DATABASE_URL", "mysql://user:not-a-real-password@localhost/test")
    with pytest.raises(ValidationError) as error:
        Settings()
    assert "not-a-real-password" not in str(error.value)
