"""Run the whole pipeline with one command.

Run with: uv run python -m data_pipeline.run
"""

import argparse
import logging
from collections.abc import Sequence
from datetime import date
from pathlib import Path

import psycopg
from alembic import command
from alembic.config import Config

from data_pipeline import generate, load, summaries
from groceryassist.config import Settings
from groceryassist.logs import log_step, setup_logging

logger = logging.getLogger("data_pipeline.run")


def prepare_database() -> None:
    """Check that Postgres is reachable, then create any missing tables."""
    with log_step(logger, "prepare_database"):
        try:
            psycopg.connect(str(Settings().database_url), connect_timeout=5).close()
        except psycopg.OperationalError as error:
            raise SystemExit(
                f"Cannot connect to the database: {error}\n"
                "If it is not running, start it with: docker compose up -d --wait"
            ) from None
        command.upgrade(Config(toml_file=summaries.PROJECT / "pyproject.toml"), "head")


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Generate, check, load and summarise the data.")
    parser.add_argument("--as-of", type=date.fromisoformat, default=date(2026, 12, 1))
    parser.add_argument("--folder", type=Path, default=Path("data/raw"))
    args = parser.parse_args(argv)
    folder = str(args.folder)

    # Each step stops the program if it fails, so later steps never see bad data.
    prepare_database()
    generate.main(["--as-of", args.as_of.isoformat(), "--out", folder])
    load.main(["--from", folder])
    summaries.main()


if __name__ == "__main__":
    setup_logging(Settings().log_level, Settings().passwords)
    main()
