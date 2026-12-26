"""Runs the dbt project, then compares its numbers with the same sums done in Python."""

import subprocess
from collections import defaultdict
from collections.abc import Callable, Iterator
from datetime import date
from decimal import Decimal

import psycopg
import pytest
from alembic import command
from psycopg import sql

from data_pipeline import load as loader
from data_pipeline import summaries
from data_pipeline.generate import Dataset, Order, generate, is_late
from data_pipeline.generate import main as write_files
from tests.database import alembic_config, temporary_database

pytestmark = pytest.mark.integration

TEST_DATABASE = "groceryassist_test_dbt"


@pytest.fixture(scope="module")
def database_url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    folder = tmp_path_factory.mktemp("raw")
    with temporary_database(TEST_DATABASE) as url, pytest.MonkeyPatch.context() as patch:
        command.upgrade(alembic_config(url), "head")
        write_files(["--out", str(folder)])
        patch.setenv("DATABASE_URL", url)
        loader.main(["--from", str(folder)])

        summaries.main()
        yield url


@pytest.fixture(scope="module")
def data() -> Dataset:
    return generate(seed=42, customers=500, orders=5000, as_of=date(2026, 12, 1))


def expected_summary(
    data: Dataset, group: Callable[[Order], object]
) -> list[tuple[object, int, int, int, Decimal]]:
    order_of_complaint = {row.complaint_id: row.order_id for row in data.complaints}
    refunded: dict[int, Decimal] = defaultdict(Decimal)
    for refund in data.refunds:
        if refund.status == "paid":
            refunded[order_of_complaint[refund.complaint_id]] += refund.amount

    groups: dict[object, list[Order]] = defaultdict(list)
    for order in data.orders:
        if order.status == "delivered":
            groups[group(order)].append(order)
    return [
        (
            key,
            len(orders),
            sum(map(is_late, orders)),
            sum(order.order_id in refunded for order in orders),
            sum((refunded.get(order.order_id, Decimal(0)) for order in orders), Decimal(0)),
        )
        for key, orders in groups.items()
    ]


@pytest.mark.parametrize(
    ("table", "column", "group"),
    [
        ("service_by_day", "slot_date", lambda order: order.slot_start.date()),
        ("service_by_slot", "slot_hour", lambda order: order.slot_start.hour),
    ],
)
def test_summaries_match_python(
    database_url: str, data: Dataset, table: str, column: str, group: Callable[[Order], object]
) -> None:
    query = sql.SQL("""
        SELECT {}, delivered_orders, late_orders, refunded_orders, refunded_amount,
               late_delivery_rate, refund_rate
        FROM analytics.{}
    """).format(sql.Identifier(column), sql.Identifier(table))
    with psycopg.connect(database_url) as connection:
        rows = connection.execute(query).fetchall()

    assert {row[:5] for row in rows} == set(expected_summary(data, group))
    for _, delivered, late, refunded, _, late_rate, refund_rate in rows:
        assert float(late_rate) == pytest.approx(late / delivered, abs=0.0001)
        assert float(refund_rate) == pytest.approx(refunded / delivered, abs=0.0001)


@pytest.mark.parametrize(("code", "stops"), [(0, False), (1, True)])
def test_pipeline_stops_if_dbt_fails(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    code: int,
    stops: bool,
) -> None:
    done = subprocess.CompletedProcess(
        [], code, "a table is wrong\nDone. PASS=1 WARN=1 ERROR=0", ""
    )
    monkeypatch.setattr(subprocess, "run", lambda *_, **__: done)
    caplog.set_level("INFO")
    if stops:
        with pytest.raises(SystemExit, match="dbt failed"):
            summaries.main()
    else:
        summaries.main()
    # The log says what went wrong, also for a warning.
    assert "a table is wrong" in caplog.records[-1].details["dbt_output"]  # type: ignore[attr-defined]
