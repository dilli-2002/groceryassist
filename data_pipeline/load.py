"""Check the raw files, then load good rows and set bad rows aside.

Run with: uv run python -m data_pipeline.load

The files are a full copy of the store, so each run replaces the last one.
"""

import argparse
import logging
from collections import Counter
from collections.abc import Sequence
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

from data_pipeline.quality import TABLES, TableResult, check_folder
from groceryassist.config import Settings
from groceryassist.logs import log_step, setup_logging

logger = logging.getLogger("data_pipeline.load")

Results = dict[str, TableResult]

MAY_BE_EMPTY = ("complaints", "refunds")


class LoadStoppedError(Exception):
    """The files look too broken to replace the data we already have."""


def check_is_safe(results: Results, max_rejected: float) -> None:
    for table, result in results.items():
        if table not in MAY_BE_EMPTY and not result.accepted:
            raise LoadStoppedError(f"{table} has no good rows")
        if result.read and len(result.rejected) / result.read * 100 > max_rejected:
            raise LoadStoppedError(
                f"{len(result.rejected):,} of {result.read:,} rows in {table} are bad, "
                f"above the limit of {max_rejected:g}%"
            )


def load(connection: psycopg.Connection, results: Results) -> None:
    """Replace all data in one transaction: everything changes, or nothing does."""
    with connection.transaction(), connection.cursor() as cursor:
        # Refunds made by the agent go too, because the orders they belong to are replaced.
        # No CASCADE: if a future table depends on these, this fails instead of emptying it.
        cursor.execute(
            sql.SQL("TRUNCATE {}, refund_items, rejected_rows").format(
                sql.SQL(", ").join(map(sql.Identifier, results))
            )
        )
        for table, result in results.items():
            columns = list(TABLES[table].model.model_fields)
            copy_in = sql.SQL("COPY {} ({}) FROM STDIN").format(
                sql.Identifier(table), sql.SQL(", ").join(map(sql.Identifier, columns))
            )
            with cursor.copy(copy_in) as copy:
                for row in result.accepted:
                    copy.write_row([getattr(row, column) for column in columns])
            cursor.executemany(
                "INSERT INTO rejected_rows (source_table, line_number, reason, row_data) "
                "VALUES (%s, %s, %s, %s)",
                [(table, bad.line_number, bad.reason, Jsonb(bad.data)) for bad in result.rejected],
            )


def report(results: Results) -> str:
    lines = [f"{'Table':<12} {'Read':>8} {'Good':>8} {'Rejected':>9}"]
    for table, result in results.items():
        lines.append(
            f"{table:<12} {result.read:>8,} {len(result.accepted):>8,} {len(result.rejected):>9,}"
        )
    reasons = Counter(
        (table, bad.reason) for table, result in results.items() for bad in result.rejected
    )
    if reasons:
        lines += ["", "Why rows were rejected:"]
        lines += [f"{count:>5,}  {table}: {why}" for (table, why), count in reasons.most_common()]
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Check the raw data and load it into Postgres.")
    parser.add_argument("--from", dest="folder", type=Path, default=Path("data/raw"))
    parser.add_argument(
        "--max-rejected",
        type=float,
        default=10,
        metavar="PERCENT",
        help="load nothing if any table has more bad rows than this (default: 10)",
    )
    args = parser.parse_args(argv)

    with log_step(logger, "check_and_load") as details:
        try:
            results = check_folder(args.folder)
        except FileNotFoundError as error:
            raise SystemExit(
                f"{error.filename} is missing. Run: uv run python -m data_pipeline.generate"
            ) from None
        details["rows_read"] = sum(result.read for result in results.values())
        details["rows_rejected"] = sum(len(result.rejected) for result in results.values())
        print(report(results))

        try:
            check_is_safe(results, args.max_rejected)
        except LoadStoppedError as error:
            raise SystemExit(f"\nNothing was loaded: {error}.") from None
        with psycopg.connect(str(Settings().database_url), connect_timeout=5) as connection:
            load(connection, results)
    print("\nGood rows are loaded. Rejected rows are in the rejected_rows table.")


if __name__ == "__main__":
    setup_logging(Settings().log_level, Settings().secrets)
    main()
