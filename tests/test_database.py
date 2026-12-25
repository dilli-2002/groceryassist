"""Tests against a real Postgres. Start it first with: docker compose up -d --wait

They use a separate database, so your own data is never touched.
"""

from collections.abc import Iterator
from datetime import date
from pathlib import Path

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

from data_pipeline.generate import Row, Tables, add_bad_rows, generate, to_tables
from groceryassist.config import Settings

pytestmark = pytest.mark.integration

TEST_DATABASE = "groceryassist_test"
SCHEMA = Path(__file__).parents[1] / "db" / "init" / "02-schema.sql"


def insert(connection: psycopg.Connection, table: str, rows: list[Row]) -> None:
    query = sql.SQL("INSERT INTO {} ({}) VALUES ({})").format(
        sql.Identifier(table),
        sql.SQL(", ").join(map(sql.Identifier, rows[0])),
        sql.SQL(", ").join(sql.Placeholder() * len(rows[0])),
    )
    with connection.cursor() as cursor:
        cursor.executemany(query, [list(row.values()) for row in rows])


@pytest.fixture(scope="module")
def clean_tables() -> Tables:
    return to_tables(generate(seed=1, customers=20, orders=200, as_of=date(2026, 12, 1)))


@pytest.fixture(scope="module")
def database(clean_tables: Tables) -> Iterator[Settings]:
    """A fresh database holding the clean data."""
    settings = Settings()
    drop = sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(TEST_DATABASE))
    with psycopg.connect(str(settings.database_url), autocommit=True, connect_timeout=5) as admin:
        admin.execute(drop)
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(TEST_DATABASE)))
        with psycopg.connect(make_conninfo(str(settings.database_url), dbname=TEST_DATABASE)) as db:
            db.execute(SCHEMA.read_bytes())
            for table, rows in clean_tables.items():
                insert(db, table, rows)
        yield settings
        admin.execute(drop)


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
