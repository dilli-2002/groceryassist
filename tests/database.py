"""Helpers for tests that need a real database."""

from collections.abc import Iterator
from contextlib import contextmanager
from urllib.parse import urlsplit

import psycopg
from alembic.config import Config
from psycopg import sql

from groceryassist.config import Settings


def alembic_config(database_url: str) -> Config:
    config = Config(toml_file="pyproject.toml")
    config.attributes["database_url"] = database_url
    return config


@contextmanager
def temporary_database(name: str) -> Iterator[str]:
    """Create an empty database, give its address, then remove it."""
    admin_url = str(Settings().database_url)
    drop = sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(name))
    with psycopg.connect(admin_url, autocommit=True, connect_timeout=5) as admin:
        admin.execute(drop)
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            address = urlsplit(admin_url)._replace(path=f"/{name}")
            yield address.geturl()
        finally:
            admin.execute(drop)
