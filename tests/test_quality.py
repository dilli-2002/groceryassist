from collections.abc import Iterator
from pathlib import Path

import pytest

from data_pipeline.generate import main as generate
from data_pipeline.quality import TABLES, RawRow, TableResult, check_folder, check_rows, read_csv

GOOD_ROWS: dict[str, RawRow] = {
    "customers": {
        "customer_id": "1",
        "full_name": "Mei Jones",
        "email": "customer1@example.com",
        "suburb": "Quillwood",
        "distance_km": "7.2",
        "created_at": "2026-01-01 09:00:00+11:00",
    },
    "products": {"product_id": "1", "name": "Bananas", "category": "Fruit", "price": "3.90"},
    "orders": {
        "order_id": "1",
        "customer_id": "1",
        "status": "delivered",
        "placed_at": "2026-06-01 09:00:00+10:00",
        "slot_start": "2026-06-02 17:00:00+10:00",
        "slot_end": "2026-06-02 19:00:00+10:00",
        "delivered_at": "2026-06-02 18:00:00+10:00",
        "item_count": "2",
        "total_amount": "7.80",
    },
    "order_items": {"order_id": "1", "product_id": "1", "quantity": "2", "unit_price": "3.90"},
    "complaints": {
        "complaint_id": "1",
        "order_id": "1",
        "category": "damaged_item",
        "message": "Bruised.",
        "created_at": "2026-06-02 20:00:00+10:00",
    },
    "refunds": {
        "refund_id": "1",
        "complaint_id": "1",
        "amount": "49.99",
        "status": "paid",
        "decided_by": "rule",
        "requested_at": "2026-06-02 20:05:00+10:00",
    },
}


def check(table: str, *rows: RawRow) -> TableResult:
    """Check rows against a store that holds one good row in every table."""
    parents: dict[str, TableResult] = {}
    for name, good_row in GOOD_ROWS.items():
        parents[name] = check_rows(TABLES[name], [(2, good_row)], parents)
    return check_rows(TABLES[table], enumerate(rows, start=2), parents)


@pytest.mark.parametrize("table", GOOD_ROWS)
def test_good_rows_are_accepted(table: str) -> None:
    result = check(table, GOOD_ROWS[table])
    assert (len(result.accepted), result.rejected) == (1, [])


@pytest.mark.parametrize(
    ("table", "change", "reason"),
    [
        ("customers", {"email": None}, "email: missing"),
        ("customers", {"distance_km": "-1"}, "distance_km: input should be greater"),
        ("customers", {"created_at": "2026-01-01 09:00:00"}, "created_at: input should have time"),
        ("products", {"price": "0"}, "price: input should be greater than 0"),
        ("products", {"price": "NaN"}, "price: input should be a finite number"),
        ("orders", {"order_id": "99999999999"}, "order_id: input should be less"),
        ("orders", {"total_amount": "unknown"}, "total_amount: input should be a valid decimal"),
        ("orders", {"total_amount": "7.805"}, "total_amount: decimal input should have"),
        ("orders", {"item_count": "2.5"}, "item_count: input should be a valid integer"),
        ("orders", {"status": "lost"}, "status: input should be 'scheduled'"),
        ("orders", {"slot_end": "2026-06-02 17:00:00+10:00"}, "times are in the wrong order"),
        ("orders", {"placed_at": "2026-06-03 09:00:00+10:00"}, "times are in the wrong order"),
        ("orders", {"delivered_at": None}, "delivered_at does not match status"),
        ("orders", {"status": "cancelled"}, "delivered_at does not match status"),
        ("orders", {"customer_id": "5"}, "customer_id not found in customers"),
        ("order_items", {"quantity": "-1"}, "quantity: input should be greater than 0"),
        ("order_items", {"product_id": "5"}, "product_id not found in products"),
        ("complaints", {"order_id": "5"}, "order_id not found in orders"),
        ("complaints", {"category": "rude"}, "category: input should be"),
        ("refunds", {"amount": "50.00"}, "refunds of $50 or more need a person"),
        ("refunds", {"status": "waiting"}, "decided_by does not match status"),
        ("refunds", {"decided_by": None}, "decided_by does not match status"),
        ("refunds", {"complaint_id": "5"}, "complaint_id not found in complaints"),
    ],
)
def test_bad_rows_are_rejected_with_a_reason(table: str, change: RawRow, reason: str) -> None:
    result = check(table, {**GOOD_ROWS[table], **change})
    assert result.accepted == []
    assert reason in result.rejected[0].reason


@pytest.mark.parametrize(
    ("table", "change", "reason"),
    [
        ("customers", {}, "duplicate customer_id; duplicate email"),
        ("customers", {"customer_id": "2"}, "duplicate email"),
        ("products", {"product_id": "2"}, "duplicate name"),
        ("order_items", {"quantity": "9"}, "duplicate order_id and product_id"),
    ],
)
def test_first_copy_is_kept_and_later_ones_rejected(
    table: str, change: RawRow, reason: str
) -> None:
    result = check(table, GOOD_ROWS[table], {**GOOD_ROWS[table], **change})
    assert len(result.accepted) == 1
    assert [row.reason for row in result.rejected] == [reason]


def test_a_bad_row_does_not_block_a_later_good_one() -> None:
    result = check("customers", {**GOOD_ROWS["customers"], "suburb": None}, GOOD_ROWS["customers"])
    assert (len(result.accepted), len(result.rejected)) == (1, 1)


@pytest.fixture
def folder(tmp_path: Path) -> Iterator[Path]:
    generate(["--orders", "300", "--bad-rows", "3", "--out", str(tmp_path)])
    yield tmp_path


def test_only_the_broken_generated_rows_are_rejected(folder: Path) -> None:
    results = check_folder(folder)
    rejected = {table: len(result.rejected) for table, result in results.items()}
    assert rejected == {
        "customers": 3,
        "products": 0,
        "orders": 6,
        "order_items": 3,
        "complaints": 3,
        "refunds": 3,
    }
    for table, result in results.items():
        lines = (folder / f"{table}.csv").read_text().splitlines()
        assert result.read == len(lines) - 1


def test_line_numbers_point_at_the_bad_row(folder: Path) -> None:
    bad = check_folder(folder)["customers"].rejected[0]
    line = (folder / "customers.csv").read_text().splitlines()[bad.line_number - 1]
    assert line.startswith(f"{bad.data['customer_id']},")


def test_wrong_number_of_values_is_rejected(folder: Path) -> None:
    with (folder / "products.csv").open("a") as file:
        file.write("901,Too many,Pantry,1.00,surprise\n902,Too few\n")
    rejected = check_folder(folder)["products"].rejected
    assert [row.reason for row in rejected] == [
        "extra_values: extra inputs are not permitted",
        "category: missing; price: missing",
    ]


def test_changed_columns_stop_the_check(tmp_path: Path) -> None:
    path = tmp_path / "products.csv"
    path.write_text("product_id,title\n1,Bananas\n")
    with pytest.raises(ValueError, match="expected columns"):
        list(read_csv(path, ["product_id", "name"]))
