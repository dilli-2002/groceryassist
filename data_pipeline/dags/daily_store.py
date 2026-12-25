"""Rebuild the store's data every morning.

Airflow only decides when each step runs. The steps are the same commands you can
run by hand, in the project's own environment.
"""

from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from airflow.providers.standard.operators.bash import BashOperator
from airflow.sdk import DAG

PROJECT = str(Path(__file__).parents[2])
# The day of the run by the store's clock. In UTC, 6am here is still yesterday.
RUN_TIME = "(dag_run.logical_date or dag_run.run_after)"
STORE_DATE = f"{{{{ {RUN_TIME}.astimezone(dag.timezone).strftime('%Y-%m-%d') }}}}"

with DAG(
    dag_id="daily_store",
    description="Generate the store's data, check and load it, then build the summaries",
    schedule="0 6 * * *",
    start_date=datetime(2026, 12, 1, tzinfo=ZoneInfo("Australia/Melbourne")),
    catchup=False,  # each run replaces all the data, so missed days are not needed
    max_active_runs=1,  # two runs at once would overwrite each other's files
    default_args={
        # Every step can safely run again, so a short problem fixes itself.
        "retries": 2,
        "retry_delay": timedelta(minutes=1),
        "execution_timeout": timedelta(minutes=10),
        "cwd": PROJECT,
    },
):
    generate = BashOperator(
        task_id="generate",
        bash_command=f"uv run python -m data_pipeline.generate --as-of {STORE_DATE}",
    )
    check_and_load = BashOperator(
        task_id="check_and_load",
        bash_command="uv run python -m data_pipeline.load",
    )
    build_summaries = BashOperator(
        task_id="build_summaries",
        bash_command="uv run --env-file .env dbt build --project-dir dbt --profiles-dir dbt",
    )

    # A step runs only if the one before it succeeded.
    generate >> check_and_load >> build_summaries
