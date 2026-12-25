"""Create synthetic data for the fictional grocery store.

Run with: uv run python -m data_pipeline.generate

The same seed and options always give the same files.
"""

import argparse
import csv
import logging
import math
from collections.abc import Sequence
from dataclasses import asdict, dataclass, fields
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from random import Random
from zoneinfo import ZoneInfo

from groceryassist.logs import log_step, setup_logging
from groceryassist.rules import (
    AUTOMATIC_REFUND_LIMIT,
    LATE_REFUND_MINIMUM,
    LATE_REFUND_RATE,
    MAX_DAYS_AHEAD,
    SLOT_HOURS,
    SLOT_STARTS,
)

logger = logging.getLogger("data_pipeline.generate")

STORE_TZ = ZoneInfo("Australia/Melbourne")
HISTORY_DAYS = 180
FUTURE_DAYS = 3  # upcoming orders, so customers can ask "where is my order?"

PEAK_SLOTS = (17, 19)
SLOT_POPULARITY = dict(zip(SLOT_STARTS, (2, 3, 2, 1, 2, 5, 4), strict=True))

# Made-up suburbs and their distance from the store in km.
SUBURBS = {
    "Lantern Hill": 2,
    "Pebble Flat": 4,
    "Quillwood": 7,
    "Teacup Bay": 10,
    "Marblefield": 13,
    "Foxglove Rise": 17,
    "Farthing Vale": 22,
}

FIRST_NAMES = (
    "Aisha Ben Chloe Daniel Elena Farid Grace Hiro Isla Jack Kavya Liam Mei Noah "
    "Olivia Priya Quinn Ravi Sofia Tom"
).split()
LAST_NAMES = (
    "Ahmed Brown Chen Davis Evans Fernando Garcia Haddad Ito Jones Kumar Lee "
    "Martin Nguyen Okafor Patel Rossi Singh Taylor Wilson"
).split()

CATALOGUE = {
    "Fruit and vegetables": {
        "Bananas 1kg": "3.90",
        "Royal Gala apples 1kg": "4.50",
        "Carrots 1kg": "2.20",
        "Baby spinach 120g": "3.00",
        "Tomatoes 500g": "4.20",
        "Brown onions 1kg": "2.80",
        "Avocado each": "1.90",
        "Potatoes 2kg": "5.50",
    },
    "Dairy and eggs": {
        "Full cream milk 2L": "3.60",
        "Oat milk 1L": "3.20",
        "Tasty cheese 500g": "8.50",
        "Greek yoghurt 1kg": "6.00",
        "Free range eggs 12 pack": "6.40",
        "Salted butter 250g": "4.80",
    },
    "Bakery": {
        "Wholemeal bread 700g": "3.50",
        "Sourdough loaf": "6.00",
        "Croissants 4 pack": "5.20",
        "Wraps 8 pack": "4.00",
    },
    "Meat and seafood": {
        "Chicken breast 1kg": "13.00",
        "Beef mince 500g": "8.00",
        "Salmon fillets 2 pack": "12.50",
        "Pork sausages 6 pack": "7.00",
    },
    "Pantry": {
        "Basmati rice 1kg": "4.50",
        "Spaghetti 500g": "1.80",
        "Chopped tomatoes 400g": "1.40",
        "Olive oil 750ml": "12.00",
        "Peanut butter 375g": "4.60",
        "Rolled oats 750g": "3.30",
        "Black tea 100 bags": "5.00",
        "Ground coffee 250g": "9.00",
    },
    "Frozen": {
        "Frozen peas 1kg": "3.40",
        "Vanilla ice cream 2L": "7.50",
        "Margherita pizza": "6.50",
    },
    "Household": {
        "Toilet paper 12 pack": "9.50",
        "Dishwashing liquid 500ml": "3.80",
        "Laundry powder 2kg": "14.00",
    },
}

COMPLAINT_MESSAGES = {
    "late_delivery": (
        "My order came well after the time I booked.",
        "I waited at home all evening and the driver turned up late.",
        "The delivery missed my window and I had to leave for work.",
        "Why was my shopping so late today?",
    ),
    "damaged_item": (
        "The eggs were cracked when I opened the bag.",
        "One of my items was crushed and leaking.",
        "The packaging was torn and the food was ruined.",
        "My fruit arrived bruised and I can't use it.",
    ),
    "missing_item": (
        "I paid for something that wasn't in my bags.",
        "Two things on my receipt never arrived.",
        "Part of my order is missing.",
        "I can't find one of the items I was charged for.",
    ),
    "wrong_item": (
        "You sent me a different product from the one I ordered.",
        "I got someone else's groceries.",
        "The replacement you picked is not what I wanted.",
        "This is the wrong size and brand.",
    ),
}


@dataclass(frozen=True)
class Customer:
    customer_id: int
    full_name: str
    email: str
    suburb: str
    distance_km: float
    created_at: datetime


@dataclass(frozen=True)
class Product:
    product_id: int
    name: str
    category: str
    price: Decimal


@dataclass(frozen=True)
class Order:
    order_id: int
    customer_id: int
    status: str
    placed_at: datetime
    slot_start: datetime
    slot_end: datetime
    delivered_at: datetime | None
    item_count: int
    total_amount: Decimal


@dataclass(frozen=True)
class OrderItem:
    order_id: int
    product_id: int
    quantity: int
    unit_price: Decimal


@dataclass(frozen=True)
class Complaint:
    complaint_id: int
    order_id: int
    category: str
    message: str
    created_at: datetime


@dataclass(frozen=True)
class Refund:
    refund_id: int
    complaint_id: int
    amount: Decimal
    status: str
    decided_by: str | None
    requested_at: datetime


@dataclass(frozen=True)
class Dataset:
    customers: list[Customer]
    products: list[Product]
    orders: list[Order]
    order_items: list[OrderItem]
    complaints: list[Complaint]
    refunds: list[Refund]


Row = dict[str, object]
Tables = dict[str, list[Row]]


def late_probability(slot_hour: int, distance_km: float, item_count: int) -> float:
    """Chance that an order is late. This is the pattern the ML model should find."""
    score = -4.0 + 0.09 * distance_km + 0.04 * item_count
    if slot_hour in PEAK_SLOTS:
        score += 1.3
    return 1 / (1 + math.exp(-score))


def make_customers(rng: Random, count: int, as_of: date) -> list[Customer]:
    # Everyone joins before the first order can be placed.
    first_order_day = as_of - timedelta(days=HISTORY_DAYS + 10)
    customers = []
    for customer_id in range(1, count + 1):
        suburb = rng.choice(list(SUBURBS))
        joined = first_order_day - timedelta(days=rng.randint(1, 700))
        customers.append(
            Customer(
                customer_id=customer_id,
                full_name=f"{rng.choice(FIRST_NAMES)} {rng.choice(LAST_NAMES)}",
                # example.com is reserved for documentation, so no one owns these.
                email=f"customer{customer_id}@example.com",
                suburb=suburb,
                distance_km=round(SUBURBS[suburb] + rng.uniform(-1, 1), 1),
                created_at=random_time(rng, joined),
            )
        )
    return customers


def make_products() -> list[Product]:
    items = [
        (name, category, price)
        for category, products in CATALOGUE.items()
        for name, price in products.items()
    ]
    return [
        Product(product_id, name, category, Decimal(price))
        for product_id, (name, category, price) in enumerate(items, start=1)
    ]


def make_order(
    rng: Random, order_id: int, customer: Customer, products: list[Product], as_of: date
) -> tuple[Order, list[OrderItem]]:
    basket = rng.sample(products, rng.randint(1, 20))
    items = [
        OrderItem(order_id, product.product_id, rng.choice((1, 1, 1, 2, 3)), product.price)
        for product in basket
    ]
    item_count = sum(item.quantity for item in items)

    slot_day = as_of + timedelta(days=rng.randint(-HISTORY_DAYS, FUTURE_DAYS - 1))
    slot_hour = rng.choices(list(SLOT_POPULARITY), weights=list(SLOT_POPULARITY.values()))[0]
    slot_start = datetime.combine(slot_day, time(slot_hour), STORE_TZ)
    slot_end = slot_start + timedelta(hours=SLOT_HOURS)

    # as_of is the start of that day, so every order was placed on an earlier day.
    days_ahead = max(rng.randint(1, MAX_DAYS_AHEAD), (slot_day - as_of).days + 1)
    placed_at = random_time(rng, slot_day - timedelta(days=days_ahead))

    delivered_at = None
    if rng.random() < 0.03:
        status = "cancelled"
    elif slot_day >= as_of:
        status = "scheduled"
    else:
        status = "delivered"
        if rng.random() < late_probability(slot_hour, customer.distance_km, item_count):
            minutes_late = min(5 + int(rng.expovariate(1 / 30)), 150)
            delivered_at = slot_end + timedelta(minutes=minutes_late)
        else:
            delivered_at = slot_start + timedelta(minutes=rng.randint(0, SLOT_HOURS * 60))

    order = Order(
        order_id=order_id,
        customer_id=customer.customer_id,
        status=status,
        placed_at=placed_at,
        slot_start=slot_start,
        slot_end=slot_end,
        delivered_at=delivered_at,
        item_count=item_count,
        total_amount=sum((item.quantity * item.unit_price for item in items), Decimal(0)),
    )
    return order, items


def make_complaints(rng: Random, orders: list[Order], as_of: date) -> list[Complaint]:
    end = datetime.combine(as_of, time(0), STORE_TZ)
    other_categories = [name for name in COMPLAINT_MESSAGES if name != "late_delivery"]
    complaints: list[Complaint] = []
    for order in orders:
        if order.delivered_at is None:
            continue
        late = is_late(order)
        if rng.random() >= (0.45 if late else 0.06):
            continue
        category = "late_delivery" if late and rng.random() < 0.8 else rng.choice(other_categories)
        created_at = order.delivered_at + timedelta(minutes=rng.randint(5, 24 * 60))
        message = rng.choice(COMPLAINT_MESSAGES[category])
        if created_at < end:
            complaints.append(
                Complaint(len(complaints) + 1, order.order_id, category, message, created_at)
            )
    return complaints


def make_refunds(
    rng: Random,
    complaints: list[Complaint],
    orders: list[Order],
    order_items: list[OrderItem],
    as_of: date,
) -> list[Refund]:
    end = datetime.combine(as_of, time(0), STORE_TZ)
    totals = {order.order_id: order.total_amount for order in orders}
    item_costs: dict[int, list[Decimal]] = {}
    for item in order_items:
        item_costs.setdefault(item.order_id, []).append(item.quantity * item.unit_price)

    refunds: list[Refund] = []
    for complaint in complaints:
        late = complaint.category == "late_delivery"
        if rng.random() >= (0.35 if late else 0.85):
            continue
        total, costs = totals[complaint.order_id], item_costs[complaint.order_id]
        if late:
            amount = max(total * LATE_REFUND_RATE, LATE_REFUND_MINIMUM).quantize(Decimal("0.01"))
        elif rng.random() < 0.15:  # the whole order was unusable
            amount = total
        else:
            amount = sum(rng.sample(costs, min(rng.randint(1, 3), len(costs))), Decimal(0))

        requested_at = complaint.created_at + timedelta(minutes=rng.randint(1, 10))
        hours_to_decide = rng.randint(1, 72)
        if requested_at >= end:
            continue
        status = "paid"
        decided_by: str | None = "rule"
        if amount >= AUTOMATIC_REFUND_LIMIT:
            if requested_at + timedelta(hours=hours_to_decide) >= end:
                status, decided_by = "waiting", None
            else:
                status = "declined" if rng.random() < 0.15 else "paid"
                decided_by = "person"
        refunds.append(
            Refund(
                len(refunds) + 1, complaint.complaint_id, amount, status, decided_by, requested_at
            )
        )
    return refunds


def generate(seed: int, customers: int, orders: int, as_of: date) -> Dataset:
    """Build a clean dataset as it would look at the start of the as_of day."""
    rng = Random(seed)
    all_customers = make_customers(rng, customers, as_of)
    products = make_products()
    all_orders: list[Order] = []
    all_items: list[OrderItem] = []
    for order_id in range(1, orders + 1):
        order, items = make_order(rng, order_id, rng.choice(all_customers), products, as_of)
        all_orders.append(order)
        all_items.extend(items)
    complaints = make_complaints(rng, all_orders, as_of)
    refunds = make_refunds(rng, complaints, all_orders, all_items, as_of)
    return Dataset(all_customers, products, all_orders, all_items, complaints, refunds)


def is_late(order: Order) -> bool:
    return order.delivered_at is not None and order.delivered_at > order.slot_end


def random_time(rng: Random, day: date) -> datetime:
    """A moment between 6am and 10pm on the given day."""
    return datetime.combine(day, time(rng.randint(6, 21), rng.randint(0, 59)), STORE_TZ)


def to_tables(data: Dataset) -> Tables:
    """Turn the dataset into plain rows, one list per table."""
    return {
        table.name: [asdict(row) for row in getattr(data, table.name)] for table in fields(data)
    }


def add_bad_rows(tables: Tables, copies: int) -> int:
    """Append broken rows for the quality checks to catch. Returns how many were added."""
    customer, order = tables["customers"][0], tables["orders"][0]
    item = tables["order_items"][0]
    in_basket = {row["product_id"] for row in tables["order_items"] if row["order_id"] == 1}
    unused = [row["product_id"] for row in tables["products"] if row["product_id"] not in in_basket]
    added = 0
    for n in range(copies):
        # IDs from 900001 upwards, so a bad row breaks only the rule named beside it.
        new_id = 900_001 + n
        bad_rows: list[tuple[str, Row]] = [
            ("customers", {**customer, "customer_id": new_id, "email": None}),  # missing value
            ("orders", dict(tables["orders"][n % len(tables["orders"])])),  # duplicate
            ("orders", {**order, "order_id": new_id, "total_amount": "unknown"}),  # wrong type
            ("order_items", {**item, "product_id": unused[n], "quantity": -1}),  # impossible value
            (
                "complaints",  # order does not exist
                {
                    "complaint_id": new_id,
                    "order_id": 999_999,
                    "category": "missing_item",
                    "message": "Part of my order is missing.",
                    "created_at": order["placed_at"],
                },
            ),
            (
                "refunds",  # too large to be approved without a person
                {
                    "refund_id": new_id,
                    "complaint_id": 1,
                    "amount": "80.00",
                    "status": "paid",
                    "decided_by": "rule",
                    "requested_at": order["placed_at"],
                },
            ),
        ]
        for table, row in bad_rows:
            tables[table].append(row)
            added += 1
    return added


def write_csvs(tables: Tables, folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    columns = {
        "customers": Customer,
        "products": Product,
        "orders": Order,
        "order_items": OrderItem,
        "complaints": Complaint,
        "refunds": Refund,
    }
    for table, rows in tables.items():
        with (folder / f"{table}.csv").open("w", newline="", encoding="utf-8") as file:
            names = [field.name for field in fields(columns[table])]
            writer = csv.DictWriter(file, names, lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)


def positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return number


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Create synthetic grocery store data.")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--customers", type=positive_int, default=500)
    parser.add_argument("--orders", type=positive_int, default=5000)
    parser.add_argument("--as-of", type=date.fromisoformat, default=date(2026, 12, 1))
    parser.add_argument("--bad-rows", type=int, choices=range(11), default=3, metavar="0-10")
    parser.add_argument("--out", type=Path, default=Path("data/raw"))
    args = parser.parse_args(argv)

    with log_step(logger, "generate") as details:
        data = generate(args.seed, args.customers, args.orders, args.as_of)
        tables = to_tables(data)
        bad = add_bad_rows(tables, args.bad_rows)
        write_csvs(tables, args.out)
        details.update(as_of=args.as_of, rows_written=sum(map(len, tables.values())))

    for table, rows in tables.items():
        print(f"{table:12} {len(rows):>7,} rows")
    delivered = [order for order in data.orders if order.delivered_at]
    if delivered:
        print(f"Late: {sum(map(is_late, delivered)) / len(delivered):.1%} of delivered orders")
    print(f"Bad rows added on purpose: {bad}")
    print(f"Saved to {args.out}/")


if __name__ == "__main__":
    setup_logging()
    main()
