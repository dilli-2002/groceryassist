"""Helpers for tests that need a real database."""

from collections.abc import Iterator
from contextlib import contextmanager
from urllib.parse import urlsplit

import psycopg
from alembic.config import Config
from psycopg import sql

from data_pipeline.generate import Row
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


def insert(connection: psycopg.Connection, table: str, rows: list[Row]) -> None:
    query = sql.SQL("INSERT INTO {} ({}) VALUES ({})").format(
        sql.Identifier(table),
        sql.SQL(", ").join(map(sql.Identifier, rows[0])),
        sql.SQL(", ").join(sql.Placeholder() * len(rows[0])),
    )
    with connection.cursor() as cursor:
        cursor.executemany(query, [list(row.values()) for row in rows])
