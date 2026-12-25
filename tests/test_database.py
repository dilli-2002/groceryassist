"""Tests against a real Postgres. Start it first with: docker compose up -d --wait

They use a separate database, so your own data is never touched.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from urllib.parse import urlsplit

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from psycopg import sql
from psycopg.conninfo import make_conninfo

from data_pipeline.generate import Row, Tables, add_bad_rows, generate, to_tables
from groceryassist.config import Settings

pytestmark = pytest.mark.integration

TEST_DATABASE = "groceryassist_test"


def insert(connection: psycopg.Connection, table: str, rows: list[Row]) -> None:
    query = sql.SQL("INSERT INTO {} ({}) VALUES ({})").format(
        sql.Identifier(table),
        sql.SQL(", ").join(map(sql.Identifier, rows[0])),
        sql.SQL(", ").join(sql.Placeholder() * len(rows[0])),
    )
    with connection.cursor() as cursor:
        cursor.executemany(query, [list(row.values()) for row in rows])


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


def describe_schema(database_url: str) -> list[tuple[object, ...]]:
    """Every column, rule, index and permission in the database."""
    with psycopg.connect(database_url) as connection:
        return connection.execute("""
            SELECT 'column', table_name::text, column_name::text,
                   concat_ws(' ', data_type, numeric_precision, numeric_scale, is_nullable)
            FROM information_schema.columns WHERE table_schema = 'public'
            UNION ALL
            SELECT 'rule', conrelid::regclass::text, conname::text, pg_get_constraintdef(oid)
            FROM pg_constraint WHERE connamespace = 'public'::regnamespace
            UNION ALL
            SELECT 'index', tablename::text, indexname::text, indexdef
            FROM pg_indexes WHERE schemaname = 'public'
            UNION ALL
            SELECT 'permission', table_name::text, grantee::text, privilege_type::text
            FROM information_schema.role_table_grants WHERE table_schema = 'public'
            ORDER BY 1, 2, 3, 4
        """).fetchall()


@pytest.fixture(scope="module")
def clean_tables() -> Tables:
    return to_tables(generate(seed=1, customers=20, orders=200, as_of=date(2026, 12, 1)))


@pytest.fixture(scope="module")
def database(clean_tables: Tables) -> Iterator[Settings]:
    """A fresh database, built by the migrations, holding the clean data."""
    with temporary_database(TEST_DATABASE) as url:
        command.upgrade(alembic_config(url), "head")
        with psycopg.connect(url) as connection:
            for table, rows in clean_tables.items():
                insert(connection, table, rows)
        yield Settings()


@pytest.fixture
def owner(database: Settings) -> Iterator[psycopg.Connection]:
    conninfo = make_conninfo(str(database.database_url), dbname=TEST_DATABASE)
    with psycopg.connect(conninfo) as connection:
        yield connection
        connection.rollback()


@pytest.fixture
def readonly(database: Settings) -> Iterator[psycopg.Connection]:
    conninfo = make_conninfo(str(database.database_readonly_url), dbname=TEST_DATABASE)
    with psycopg.connect(conninfo) as connection:
        yield connection
        connection.rollback()


def test_migrations_can_be_undone_and_redone() -> None:
    with temporary_database("groceryassist_test_migrations") as url:
        config = alembic_config(url)
        command.upgrade(config, "head")
        first = describe_schema(url)

        command.downgrade(config, "base")
        # Alembic keeps its own table, which records the current version.
        assert {row[1] for row in describe_schema(url)} == {"alembic_version"}

        command.upgrade(config, "head")
        assert describe_schema(url) == first


def test_generated_data_fits_the_schema(owner: psycopg.Connection, clean_tables: Tables) -> None:
    for table, rows in clean_tables.items():
        query = sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table))
        assert owner.execute(query).fetchone() == (len(rows),)


def test_every_bad_row_is_refused(owner: psycopg.Connection, clean_tables: Tables) -> None:
    dirty = {table: list(rows) for table, rows in clean_tables.items()}
    added = add_bad_rows(dirty, copies=1)

    errors = []
    for table, rows in dirty.items():
        for row in rows[len(clean_tables[table]) :]:
            with pytest.raises(psycopg.Error) as error, owner.transaction():
                insert(owner, table, [row])
            errors.append(error.type)

    assert len(errors) == added
    assert set(errors) == {
        psycopg.errors.NotNullViolation,
        psycopg.errors.UniqueViolation,
        psycopg.errors.InvalidTextRepresentation,
        psycopg.errors.CheckViolation,
        psycopg.errors.ForeignKeyViolation,
    }


@pytest.mark.parametrize(
    "change",
    [
        "status = 'lost'",
        "slot_end = slot_start",
        "placed_at = slot_end",
        "status = 'delivered', delivered_at = NULL",
        "status = 'scheduled', delivered_at = slot_end",
        "item_count = 0",
        "total_amount = -1",
    ],
)
def test_impossible_orders_are_refused(owner: psycopg.Connection, change: str) -> None:
    with pytest.raises(psycopg.errors.CheckViolation):
        owner.execute(sql.SQL("UPDATE orders SET {}").format(sql.SQL(change)))


def test_readonly_user_can_read(readonly: psycopg.Connection, clean_tables: Tables) -> None:
    row = readonly.execute("SELECT count(*) FROM orders").fetchone()
    assert row == (len(clean_tables["orders"]),)


@pytest.mark.parametrize(
    "query",
    [
        "INSERT INTO products VALUES (999, 'Test', 'Test', 1)",
        "UPDATE orders SET total_amount = 0",
        "DELETE FROM complaints",
        "TRUNCATE complaints",
        "DROP TABLE complaints",
        "CREATE TABLE notes (id integer)",
        "SET ROLE groceryassist",
    ],
)
def test_readonly_user_cannot_change_anything(readonly: psycopg.Connection, query: str) -> None:
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        readonly.execute(sql.SQL(query))


def test_readonly_queries_have_a_time_limit(readonly: psycopg.Connection) -> None:
    assert readonly.execute("SHOW statement_timeout").fetchone() == ("5s",)
