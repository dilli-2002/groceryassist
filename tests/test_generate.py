from collections.abc import Callable
from datetime import date
from pathlib import Path

import pytest

from data_pipeline.generate import (
    PEAK_SLOTS,
    Dataset,
    Order,
    add_bad_rows,
    generate,
    is_late,
    main,
    to_tables,
)

AS_OF = date(2026, 12, 1)


@pytest.fixture(scope="module")
def data() -> Dataset:
    return generate(seed=42, customers=500, orders=5000, as_of=AS_OF)


def late_rate(data: Dataset, matches: Callable[[Order], bool]) -> float:
    orders = [order for order in data.orders if order.delivered_at and matches(order)]
    return sum(map(is_late, orders)) / len(orders)


def test_same_seed_writes_identical_files(tmp_path: Path) -> None:
    for name, seed in (("a", "1"), ("b", "1"), ("c", "2")):
        main(["--seed", seed, "--orders", "200", "--out", str(tmp_path / name)])

    def contents(name: str) -> dict[str, bytes]:
        return {path.name: path.read_bytes() for path in (tmp_path / name).iterdir()}

    assert len(contents("a")) == 6
    assert contents("a") == contents("b")
    assert contents("a") != contents("c")


def test_peak_slots_are_late_more_often(data: Dataset) -> None:
    peak = late_rate(data, lambda order: order.slot_start.hour in PEAK_SLOTS)
    quiet = late_rate(data, lambda order: order.slot_start.hour not in PEAK_SLOTS)
    assert peak > quiet * 1.5


def test_long_distances_are_late_more_often(data: Dataset) -> None:
    distance = {customer.customer_id: customer.distance_km for customer in data.customers}
    far = late_rate(data, lambda order: distance[order.customer_id] > 15)
    near = late_rate(data, lambda order: distance[order.customer_id] < 6)
    assert far > near * 1.5


def test_big_orders_are_late_more_often(data: Dataset) -> None:
    big = late_rate(data, lambda order: order.item_count > 22)
    small = late_rate(data, lambda order: order.item_count < 10)
    assert big > small * 1.3


def test_clean_data_is_consistent(data: Dataset) -> None:
    customer_ids = {customer.customer_id for customer in data.customers}
    orders = {order.order_id: order for order in data.orders}
    counts = dict.fromkeys(orders, 0)
    totals = {order_id: 0 * data.orders[0].total_amount for order_id in orders}
    for item in data.order_items:
        counts[item.order_id] += item.quantity
        totals[item.order_id] += item.quantity * item.unit_price

    for order in data.orders:
        assert order.customer_id in customer_ids
        assert order.placed_at < order.slot_start < order.slot_end
        assert order.placed_at.date() < AS_OF
        assert (order.delivered_at is not None) == (order.status == "delivered")
        assert order.item_count == counts[order.order_id]
        assert order.total_amount == totals[order.order_id]
    for complaint in data.complaints:
        delivered_at = orders[complaint.order_id].delivered_at
        assert delivered_at is not None and complaint.created_at > delivered_at


def test_large_refunds_are_never_automatic(data: Dataset) -> None:
    totals = {order.order_id: order.total_amount for order in data.orders}
    complaints = {complaint.complaint_id: complaint for complaint in data.complaints}
    for refund in data.refunds:
        complaint = complaints[refund.complaint_id]
        assert 0 < refund.amount <= totals[complaint.order_id]
        assert refund.requested_at > complaint.created_at
        assert (refund.decided_by == "rule") == (refund.amount < 50)
    assert {refund.status for refund in data.refunds} >= {"paid", "declined"}


def test_emails_cannot_belong_to_real_people(data: Dataset) -> None:
    assert all(customer.email.endswith("@example.com") for customer in data.customers)


def test_bad_rows_are_added_without_changing_good_rows(data: Dataset) -> None:
    clean, dirty = to_tables(data), to_tables(data)
    added = add_bad_rows(dirty, copies=2)

    assert added == 12
    assert sum(map(len, dirty.values())) == sum(map(len, clean.values())) + added
    for table, rows in clean.items():
        assert dirty[table][: len(rows)] == rows

    keys = [(row["order_id"], row["product_id"]) for row in dirty["order_items"]]
    assert len(keys) == len(set(keys))
