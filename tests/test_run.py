"""Runs the whole pipeline as a separate program, the way a person would."""

import json
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest

from groceryassist.config import Settings
from tests.database import temporary_database

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def empty_database() -> Iterator[str]:
    with temporary_database("groceryassist_test_run") as url:
        yield url


def run(database_url: str, folder: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "data_pipeline.run", "--folder", str(folder)],
        env={**os.environ, "DATABASE_URL": database_url, "LOG_LEVEL": "INFO"},
        capture_output=True,
        text=True,
    )


def test_one_command_fills_an_empty_database(empty_database: str, tmp_path: Path) -> None:
    result = run(empty_database, tmp_path)
    assert result.returncode == 0, result.stderr

    logs = [json.loads(line) for line in result.stderr.splitlines()]
    finished = [entry for entry in logs if entry["event"] == "step finished"]
    assert [entry["step"] for entry in finished] == [
        "prepare_database",
        "generate",
        "check_and_load",
        "build_summaries",
    ]
    assert finished[2]["rows_rejected"] == 18
    assert "WARN=0 ERROR=0" in finished[3]["totals"]
    assert "Why rows were rejected:" in result.stdout

    with psycopg.connect(empty_database) as connection:
        row = connection.execute("SELECT count(*) FROM analytics.service_by_slot").fetchone()
    assert row == (7,)


def test_wrong_password_stops_early_and_is_not_shown(tmp_path: Path) -> None:
    address = str(Settings().database_url).replace(Settings().database_password, "wrong-pw-123")
    result = run(address, tmp_path)

    assert result.returncode == 1
    assert json.loads(result.stderr.splitlines()[1])["event"] == "step failed"
    assert "docker compose up -d --wait" in result.stderr
    assert "step finished" not in result.stderr
    assert "wrong-pw-123" not in result.stderr + result.stdout
