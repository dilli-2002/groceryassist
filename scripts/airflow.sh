#!/usr/bin/env bash
# Run Airflow with this project's settings, for example: scripts/airflow.sh standalone
set -euo pipefail

project="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

export AIRFLOW_HOME="${AIRFLOW_HOME:-$HOME/airflow}" # its database, logs and login
export AIRFLOW__CORE__DAGS_FOLDER="$project/data_pipeline/dags"
export AIRFLOW__CORE__LOAD_EXAMPLES=False
export AIRFLOW__API__HOST=127.0.0.1 # reachable from this computer only
export AIRFLOW__USAGE_DATA_COLLECTION__ENABLED=False

exec airflow "$@"
