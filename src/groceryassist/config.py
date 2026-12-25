"""Application settings, read from environment variables or a local .env file."""

from functools import lru_cache
from typing import Literal
from urllib.parse import unquote

from pydantic import Field, PostgresDsn
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Settings are checked when created, so a bad value stops the app early."""

    model_config = SettingsConfigDict(
        env_file=".env",
        extra="ignore",
        hide_input_in_errors=True,  # keep passwords out of error messages
    )

    environment: Literal["local", "test", "production"] = "local"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    # No defaults: the app must not start without knowing its database.
    # repr=False keeps the password out of printed settings.
    database_url: PostgresDsn = Field(repr=False)
    # For the agent's lookups. This user cannot change data.
    database_readonly_url: PostgresDsn = Field(repr=False)

    @property
    def database_password(self) -> str:
        return password_in(self.database_url)

    @property
    def passwords(self) -> list[str]:
        """Everything the logs must hide."""
        found = [self.database_password, password_in(self.database_readonly_url)]
        return [password for password in found if password]


def password_in(url: PostgresDsn) -> str:
    return unquote(url.hosts()[0]["password"] or "")


@lru_cache
def get_settings() -> Settings:
    """Read the settings once and reuse them."""
    return Settings()
