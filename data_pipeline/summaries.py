"""Build the summary tables with dbt.

Run with: uv run python -m data_pipeline.summaries
"""

import logging
import os
import subprocess
import sys
from pathlib import Path

from groceryassist.config import Settings
from groceryassist.logs import log_step, setup_logging

PROJECT = Path(__file__).parents[1]

logger = logging.getLogger("data_pipeline.summaries")


def main() -> None:
    settings = Settings()
    with log_step(logger, "build_summaries") as details:
        result = subprocess.run(  # noqa: S603 - fixed command
            [
                Path(sys.executable).with_name("dbt"),
                "--no-use-colors",
                "build",
                "--project-dir=dbt",
                "--profiles-dir=dbt",
            ],
            cwd=PROJECT,
            env={
                **os.environ,
                "POSTGRES_PASSWORD": settings.database_password,
                "DBT_DATABASE": (settings.database_url.path or "").removeprefix("/"),
            },
            capture_output=True,
            text=True,
        )
        lines = [line for line in result.stdout.splitlines() if line.strip()]
        # dbt ends with totals, such as "Done. PASS=20 WARN=0 ERROR=0"
        details["totals"] = next((line for line in reversed(lines) if "PASS=" in line), None)
        if result.returncode != 0 or "WARN=0" not in str(details["totals"]):
            details["dbt_output"] = [*lines[-40:], *result.stderr.splitlines()[-10:]]
        if result.returncode != 0:
            raise SystemExit("dbt failed. Its output is in the log line above.")


if __name__ == "__main__":
    setup_logging(Settings().log_level, Settings().passwords)
    main()
