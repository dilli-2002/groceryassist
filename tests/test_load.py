"""Tests of the whole load, from files to Postgres."""

from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from alembic import command
from psycopg import sql

from data_pipeline import load as loader
from data_pipeline.generate import main as generate
from tests.database import alembic_config, temporary_database

pytestmark = pytest.mark.integration

COUNTS = ["customers", "products", "orders", "order_items", "complaints", "rejected_rows"]


@pytest.fixture(scope="module")
def database_url() -> Iterator[str]:
    with temporary_database("groceryassist_test_load") as url:
        command.upgrade(alembic_config(url), "head")
        yield url


@pytest.fixture
def folder(tmp_path: Path, database_url: str, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Fresh files, with the loader pointed at the test database."""
    monkeypatch.setenv("DATABASE_URL", database_url)
    generate(["--orders", "300", "--out", str(tmp_path)])
    return tmp_path


def contents(database_url: str) -> dict[str, list[tuple[object, ...]]]:
    with psycopg.connect(database_url) as connection:
        return {
            table: connection.execute(
                sql.SQL("SELECT * FROM {} ORDER BY 1, 2").format(sql.Identifier(table))
            ).fetchall()
            for table in COUNTS
        }


def test_load_keeps_good_rows_and_sets_bad_rows_aside(
    folder: Path, database_url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    loader.main(["--from", str(folder)])

    rows = contents(database_url)
    assert len(rows["customers"]) == 500
    assert len(rows["orders"]) == 300
    assert len(rows["rejected_rows"]) == 15
    assert "3  orders: duplicate order_id" in capsys.readouterr().out


def test_values_are_unchanged_by_loading(folder: Path, database_url: str) -> None:
    loader.main(["--from", str(folder)])
    with psycopg.connect(database_url) as connection:
        loaded = connection.execute(
            "SELECT order_id::text, total_amount::text FROM orders ORDER BY orders.order_id"
        ).fetchall()
    lines = (folder / "orders.csv").read_text().splitlines()[1:301]
    assert loaded == [(line.split(",")[0], line.split(",")[-1]) for line in lines]


def test_loading_twice_changes_nothing(folder: Path, database_url: str) -> None:
    loader.main(["--from", str(folder)])
    first = contents(database_url)
    loader.main(["--from", str(folder)])
    second = contents(database_url)

    assert len(second.pop("rejected_rows")) == len(first.pop("rejected_rows"))
    assert second == first


def test_very_bad_files_do_not_replace_good_data(folder: Path, database_url: str) -> None:
    loader.main(["--from", str(folder)])
    before = contents(database_url)

    with pytest.raises(SystemExit, match="Nothing was loaded: 3 of 503 rows in customers"):
        loader.main(["--from", str(folder), "--max-rejected", "0.5"])
    header = (folder / "orders.csv").read_text().splitlines()[0]
    (folder / "orders.csv").write_text(header + "\n")
    with pytest.raises(SystemExit, match="orders has no good rows"):
        loader.main(["--from", str(folder), "--max-rejected", "100"])

    assert contents(database_url) == before


def test_a_crash_halfway_keeps_the_old_data(
    folder: Path, database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    loader.main(["--from", str(folder)])
    before = contents(database_url)

    def broken(data: object) -> None:
        raise RuntimeError("lost connection")

    monkeypatch.setattr(loader, "Jsonb", broken)
    with pytest.raises(RuntimeError):
        loader.main(["--from", str(folder)])
    assert contents(database_url) == before


def test_missing_files_give_a_helpful_message(tmp_path: Path) -> None:
    with pytest.raises(SystemExit, match=r"Run: uv run python -m data_pipeline.generate"):
        loader.main(["--from", str(tmp_path)])
