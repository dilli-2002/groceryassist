"""Quality checks for the raw data. This file never touches the database."""

import csv
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)

from groceryassist.rules import AUTOMATIC_REFUND_LIMIT

# These limits match the database columns, so a checked row always fits.
PositiveInt = Annotated[int, Field(gt=0, le=2_147_483_647)]
Text = Annotated[str, Field(min_length=1)]
Money = Annotated[Decimal, Field(ge=0, max_digits=10, decimal_places=2)]

RawRow = dict[str, str | None]


class CleanRow(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Customer(CleanRow):
    customer_id: PositiveInt
    full_name: Text
    email: Text
    suburb: Text
    distance_km: Annotated[Decimal, Field(ge=0, max_digits=5, decimal_places=1)]
    created_at: AwareDatetime


class Product(CleanRow):
    product_id: PositiveInt
    name: Text
    category: Text
    price: Annotated[Money, Field(gt=0)]


class Order(CleanRow):
    order_id: PositiveInt
    customer_id: PositiveInt
    status: Literal["scheduled", "delivered", "cancelled"]
    placed_at: AwareDatetime
    slot_start: AwareDatetime
    slot_end: AwareDatetime
    delivered_at: AwareDatetime | None
    item_count: PositiveInt
    total_amount: Money

    @model_validator(mode="after")
    def check_times(self) -> Self:
        if not self.placed_at <= self.slot_start < self.slot_end:
            raise ValueError("order and slot times are in the wrong order")
        if (self.status == "delivered") != (self.delivered_at is not None):
            raise ValueError("delivered_at does not match status")
        return self


class OrderItem(CleanRow):
    order_id: PositiveInt
    product_id: PositiveInt
    quantity: PositiveInt
    unit_price: Money


class Complaint(CleanRow):
    complaint_id: PositiveInt
    order_id: PositiveInt
    category: Literal["late_delivery", "damaged_item", "missing_item", "wrong_item"]
    message: Text
    created_at: AwareDatetime


class Refund(CleanRow):
    refund_id: PositiveInt
    complaint_id: PositiveInt
    amount: Annotated[Money, Field(gt=0)]
    status: Literal["paid", "waiting", "declined"]
    decided_by: Literal["rule", "person"] | None
    requested_at: AwareDatetime

    @model_validator(mode="after")
    def check_decision(self) -> Self:
        if (self.status == "waiting") != (self.decided_by is None):
            raise ValueError("decided_by does not match status")
        if self.amount >= AUTOMATIC_REFUND_LIMIT and self.decided_by == "rule":
            raise ValueError(f"refunds of ${AUTOMATIC_REFUND_LIMIT} or more need a person")
        return self


@dataclass(frozen=True)
class Rules:
    model: type[CleanRow]
    key: tuple[str, ...]
    unique: tuple[str, ...] = ()
    links: dict[str, str] = field(default_factory=dict)  # column -> table it must exist in


# Parents come before children, because links are checked against accepted parents.
TABLES = {
    "customers": Rules(Customer, key=("customer_id",), unique=("email",)),
    "products": Rules(Product, key=("product_id",), unique=("name",)),
    "orders": Rules(Order, key=("order_id",), links={"customer_id": "customers"}),
    "order_items": Rules(
        OrderItem,
        key=("order_id", "product_id"),
        links={"order_id": "orders", "product_id": "products"},
    ),
    "complaints": Rules(Complaint, key=("complaint_id",), links={"order_id": "orders"}),
    "refunds": Rules(
        Refund,
        key=("refund_id",),
        unique=("complaint_id",),
        links={"complaint_id": "complaints"},
    ),
}


@dataclass(frozen=True)
class RejectedRow:
    line_number: int
    reason: str
    data: RawRow


@dataclass
class TableResult:
    accepted: list[CleanRow] = field(default_factory=list)
    rejected: list[RejectedRow] = field(default_factory=list)

    @property
    def read(self) -> int:
        return len(self.accepted) + len(self.rejected)


def check_folder(folder: Path) -> dict[str, TableResult]:
    """Check every file. Each row ends up accepted or rejected, never lost."""
    results: dict[str, TableResult] = {}
    for table, rules in TABLES.items():
        rows = read_csv(folder / f"{table}.csv", list(rules.model.model_fields))
        results[table] = check_rows(rules, rows, results)
    return results


def read_csv(path: Path, columns: list[str]) -> Iterator[tuple[int, RawRow]]:
    """Yield each row with its line number. Empty values become None."""
    with path.open(newline="", encoding="utf-8") as file:
        reader = csv.DictReader(file, restkey="extra_values")
        if reader.fieldnames != columns:
            raise ValueError(f"{path}: expected columns {columns}, found {reader.fieldnames}")
        for row in reader:
            yield reader.line_num, {name: value or None for name, value in row.items()}


def check_rows(
    rules: Rules, rows: Iterable[tuple[int, RawRow]], parents: dict[str, TableResult]
) -> TableResult:
    result = TableResult()
    unique_sets = [rules.key, *((column,) for column in rules.unique)]
    seen: dict[tuple[str, ...], set[tuple[object, ...]]] = {names: set() for names in unique_sets}
    known = {
        column: {getattr(row, column) for row in parents[table].accepted}
        for column, table in rules.links.items()
    }

    for line_number, data in rows:
        try:
            row = rules.model.model_validate(data)
        except ValidationError as error:
            result.rejected.append(RejectedRow(line_number, explain(error, data), data))
            continue

        values = {names: tuple(getattr(row, name) for name in names) for names in unique_sets}
        reasons = [
            f"duplicate {' and '.join(names)}"
            for names, value in values.items()
            if value in seen[names]
        ] + [
            f"{column} not found in {rules.links[column]}"
            for column, ids in known.items()
            if getattr(row, column) not in ids
        ]
        if reasons:
            result.rejected.append(RejectedRow(line_number, "; ".join(reasons), data))
            continue

        result.accepted.append(row)
        for names, value in values.items():
            seen[names].add(value)
    return result


def explain(error: ValidationError, data: RawRow) -> str:
    """Turn a validation error into a short reason, without the value itself."""
    reasons = []
    for problem in error.errors():
        if not problem["loc"]:  # a rule about the whole row
            reasons.append(problem["msg"].removeprefix("Value error, "))
            continue
        column = str(problem["loc"][0])
        missing = data.get(column) is None
        reasons.append(f"{column}: {'missing' if missing else problem['msg'].lower()}")
    return "; ".join(reasons)
