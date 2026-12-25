"""Helpers for tests that need a real database."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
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


def add_small_store(connection: psycopg.Connection, delivered_at: datetime) -> None:
    """Two customers, and one order that was 30 minutes late. Replaces what was there."""
    connection.execute(
        "TRUNCATE customers, products, orders, order_items, complaints, refunds, refund_items"
    )
    connection.execute("""
        INSERT INTO customers VALUES (1, 'Mei', 'a@example.com', 'Quillwood', 7, '2026-01-01'),
                                     (2, 'Tom', 'b@example.com', 'Quillwood', 7, '2026-01-01');
        INSERT INTO products VALUES (1, 'Eggs', 'Dairy', 9.99), (2, 'Salmon', 'Seafood', 9.99);
    """)
    slot_end = delivered_at - timedelta(minutes=30)
    slot_start = slot_end - timedelta(hours=2)
    connection.execute(
        "INSERT INTO orders VALUES (7, 1, 'delivered', %s, %s, %s, %s, 7, 69.20)",
        (slot_start, slot_start, slot_end, delivered_at),
    )
    connection.execute("INSERT INTO order_items VALUES (7, 1, 3, 6.40), (7, 2, 4, 12.50)")
