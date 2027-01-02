"""The loader for AWS, without AWS: made-up versions of S3 and the password store."""

from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import Any
from zipfile import ZIP_DEFLATED, ZipFile

import psycopg
import pytest
from alembic import command

from data_pipeline import cloud, generate
from data_pipeline.load import LoadStoppedError
from data_pipeline.quality import TABLES
from tests.database import alembic_config, temporary_database


def pack(file: Path, contents: dict[str, str]) -> Path:
    with ZipFile(file, "w", ZIP_DEFLATED) as packed:
        for name, text in contents.items():
            packed.writestr(name, text)
    return file


def every_file(text: str = "x") -> dict[str, str]:
    return {f"{table}.csv": text for table in TABLES}


def test_unpacks_only_the_files_we_expect(tmp_path: Path) -> None:
    folder = tmp_path / "inside"
    folder.mkdir()
    extra = {"../outside.txt": "bad", "other.csv": "bad"}
    cloud.unpack(pack(tmp_path / "store.zip", {**every_file(), **extra}), folder)
    assert {file.name for file in folder.iterdir()} == set(every_file())
    assert {file.name for file in tmp_path.iterdir()} == {"inside", "store.zip"}


def test_refuses_a_small_zip_that_hides_a_huge_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cloud, "MOST_BYTES", 1000)
    with pytest.raises(ValueError, match="too large"):
        cloud.unpack(pack(tmp_path / "store.zip", every_file("0" * 1000)), tmp_path)


def test_refuses_a_zip_with_a_missing_file(tmp_path: Path) -> None:
    contents = every_file()
    del contents["orders.csv"]
    with pytest.raises(KeyError, match="orders"):
        cloud.unpack(pack(tmp_path / "store.zip", contents), tmp_path)


class FakeAws:
    def __init__(self, database_url: str, files: dict[str, Path]) -> None:
        self.database_url = database_url
        self.files = files

    def get_parameter(self, Name: str, WithDecryption: bool) -> dict[str, Any]:  # noqa: N803
        assert (Name, WithDecryption) == ("/store/database-url", True)
        return {"Parameter": {"Value": self.database_url}}

    def download_file(self, bucket: str, key: str, target: str) -> None:
        assert bucket == "files"
        Path(target).write_bytes(self.files[key].read_bytes())


@pytest.fixture
def database_url() -> Iterator[str]:
    with temporary_database("groceryassist_test_cloud") as url:
        command.upgrade(alembic_config(url), "head")
        yield url
    cloud.database_url.cache_clear()


def arrived(key: str) -> dict[str, Any]:
    return {"Records": [{"s3": {"bucket": {"name": "files"}, "object": {"key": key}}}]}


@pytest.mark.integration
def test_loads_a_good_file_and_keeps_it_when_the_next_is_bad(
    database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    generate.main(["--as-of", date(2026, 12, 1).isoformat(), "--out", str(tmp_path / "raw")])
    good = {file.name: file.read_text() for file in (tmp_path / "raw").glob("*.csv")}
    only_bad_rows = good["customers.csv"].splitlines()[0] + "\nx,x,x,x,x,x\n"
    files = {
        "new store.zip": pack(tmp_path / "good.zip", good),
        "bad.zip": pack(tmp_path / "bad.zip", {**good, "customers.csv": only_bad_rows}),
    }
    fake = FakeAws(database_url, files)
    monkeypatch.setattr(cloud, "aws", lambda _: fake)
    monkeypatch.setattr(cloud, "setup_logging", lambda *_: None)
    monkeypatch.setenv("DATABASE_PARAMETER", "/store/database-url")

    cloud.handler(arrived("new+store.zip"), None)
    with pytest.raises(LoadStoppedError):
        cloud.handler(arrived("bad.zip"), None)

    with psycopg.connect(database_url) as connection:
        assert connection.execute("SELECT count(*) FROM customers").fetchone() == (500,)
