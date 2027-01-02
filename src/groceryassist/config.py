"""Application settings, read from environment variables or a local .env file."""

from functools import lru_cache
from typing import Literal
from urllib.parse import unquote

from pydantic import Field, PostgresDsn, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Settings are checked when created, so a bad value stops the app early."""

    model_config = SettingsConfigDict(
        env_file=".env",
        extra="ignore",
        env_ignore_empty=True,  # an empty line in .env means "not set"
        hide_input_in_errors=True,  # keep passwords out of error messages
    )

    environment: Literal["local", "test", "production"] = "local"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    # No defaults: the app must not start without knowing its database.
    # repr=False keeps the password out of printed settings.
    database_url: PostgresDsn = Field(repr=False)
    # For the agent's lookups. This user cannot change data.
    database_readonly_url: PostgresDsn = Field(repr=False)
    # For the refund tool. This user can add refunds, but not change them.
    database_refunds_url: PostgresDsn = Field(repr=False)
    # For staff. This user can decide waiting refunds, and change nothing else.
    database_staff_url: PostgresDsn = Field(repr=False)
    # For remembering chats and counting requests. This user cannot see the store.
    database_chats_url: PostgresDsn = Field(repr=False)

    # Tried in this order. A model without its API key is skipped.
    llm_models: list[str] = [
        "gemini/gemini-3.5-flash-lite",
        "groq/openai/gpt-oss-120b",
        "groq/qwen/qwen3.8-27b",  # has its own free daily limit
        "ollama_chat/llama3.2:3b",
    ]
    # These check each message before the agent sees it. The first is a model that the agent
    # does not use, so the checks do not use up the agent's free daily limit.
    llm_check_models: list[str] = [
        "groq/openai/gpt-oss-20b",
        "groq/qwen/qwen3.8-27b",
        "ollama_chat/llama3.2:3b",
    ]
    # A supervisor and specialists answer, instead of one agent with every tool.
    several_agents: bool = False
    llm_timeout_seconds: float = Field(default=30, gt=0)  # for one model call
    reply_timeout_seconds: float = Field(default=60, gt=0)  # for all calls of one reply
    gemini_api_key: SecretStr | None = None
    groq_api_key: SecretStr | None = None
    ollama_url: str = "http://localhost:11434"

    # Monitoring is off without both keys.
    langfuse_public_key: str | None = None
    langfuse_secret_key: SecretStr | None = None
    langfuse_url: str = "https://cloud.langfuse.com"

    # Only the web API needs these.
    sign_in_secret: SecretStr | None = Field(default=None, min_length=32)
    # Lets anyone in as a made-up customer. Only for a store where all the data is made up.
    demo_sign_in: bool = False
    # Behind a proxy, the header that carries the visitor's address. The proxy must always set
    # it itself, or visitors could make up a new address to get around the limits.
    address_header: str | None = None

    @property
    def database_password(self) -> str:
        return password_in(self.database_url)

    @property
    def secrets(self) -> list[str]:
        """Everything the logs must hide."""
        urls = (
            self.database_url,
            self.database_readonly_url,
            self.database_refunds_url,
            self.database_staff_url,
            self.database_chats_url,
        )
        found = [password_in(url) for url in urls]
        others = (
            self.gemini_api_key,
            self.groq_api_key,
            self.langfuse_secret_key,
            self.sign_in_secret,
        )
        found += [secret.get_secret_value() for secret in others if secret]
        return [secret for secret in found if secret]


def password_in(url: PostgresDsn) -> str:
    return unquote(url.hosts()[0]["password"] or "")


@lru_cache
def get_settings() -> Settings:
    """Read the settings once and reuse them."""
    return Settings()
