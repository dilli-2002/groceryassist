from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import psycopg
import pytest
from alembic import command
from psycopg.conninfo import make_conninfo
from pydantic import PostgresDsn

from data_pipeline.generate import Dataset, generate, to_tables
from data_pipeline.generate import Order as SourceOrder
from groceryassist import store as store_module
from groceryassist.config import Settings
from groceryassist.rules import STORE_TZ
from groceryassist.store import OrderSummary, Store, describe
from tests.database import alembic_config, insert, temporary_database

TEST_DATABASE = "groceryassist_test_store"
SLOT_END = datetime(2026, 12, 1, 19, tzinfo=STORE_TZ)


@pytest.mark.parametrize(
    ("delivered_at", "late"),
    [(None, False), (SLOT_END, False), (SLOT_END + timedelta(minutes=1), True)],
)
def test_late_means_after_the_slot_ends(delivered_at: datetime | None, late: bool) -> None:
    start = SLOT_END - timedelta(hours=2)
    order = OrderSummary(1, "delivered", start, SLOT_END, delivered_at, Decimal(20))
    assert order.was_late is late


@pytest.fixture(scope="module")
def data() -> Dataset:
    return generate(seed=1, customers=20, orders=200, as_of=date(2026, 12, 1))


@pytest.fixture(scope="module")
def store(data: Dataset) -> Iterator[Store]:
    """Uses the read-only user, like the agent will."""
    with temporary_database(TEST_DATABASE) as url:
        command.upgrade(alembic_config(url), "head")
        with psycopg.connect(url) as owner:
            for table, rows in to_tables(data).items():
                insert(owner, table, rows)
            # Prices go up later. Old orders must keep the price that was paid.
            owner.execute("UPDATE products SET price = price + 1")
        conninfo = make_conninfo(str(Settings().database_readonly_url), dbname=TEST_DATABASE)
        with psycopg.connect(conninfo) as connection:
            yield Store(connection)


def orders_of(data: Dataset, customer_id: int) -> list[SourceOrder]:
    return [order for order in data.orders if order.customer_id == customer_id]


@pytest.mark.integration
def test_recent_orders_are_the_customers_own_latest(store: Store, data: Dataset) -> None:
    mine = sorted(orders_of(data, 1), key=lambda one: (one.slot_start, one.order_id), reverse=True)
    assert len(mine) > 3
    assert [one.order_id for one in store.recent_orders(1, limit=3)] == [
        one.order_id for one in mine[:3]
    ]
    assert store.recent_orders(999) == []


@pytest.mark.integration
def test_order_has_its_details_and_items(store: Store, data: Dataset) -> None:
    source = next(order for order in data.orders if order.delivered_at)
    names = {product.product_id: product.name for product in data.products}
    order = store.order(source.customer_id, source.order_id)

    assert order
    assert order.summary == OrderSummary(
        source.order_id,
        source.status,
        source.slot_start,
        source.slot_end,
        source.delivered_at,
        source.total_amount,
    )
    assert [(item.name, item.quantity, item.unit_price) for item in order.items] == sorted(
        (names[item.product_id], item.quantity, item.unit_price)
        for item in data.order_items
        if item.order_id == source.order_id
    )


@pytest.mark.integration
def test_other_customers_orders_look_like_missing_ones(store: Store, data: Dataset) -> None:
    source = data.orders[0]
    assert store.order(source.customer_id + 1, source.order_id) is None
    assert store.order(source.customer_id, 999_999) is None


@pytest.mark.integration
def test_times_are_in_store_time(store: Store, data: Dataset) -> None:
    source = data.orders[0]
    store.connection.execute("SET TIME ZONE 'UTC'")
    order = store.order(source.customer_id, source.order_id)
    assert order
    assert order.summary.slot_start.hour == source.slot_start.hour
    assert order.summary.slot_start.hour != source.slot_start.astimezone(UTC).hour


@pytest.mark.integration
@pytest.mark.parametrize(
    ("words", "first"),
    [
        ("do you have any egg?", "Free range eggs 12 pack"),
        ("cheap oat milk", "Oat milk 1L"),
        ("TOMATO", "Chopped tomatoes 400g"),
        ("frozen pizzas", "Margherita pizza"),
        ("household", "Dishwashing liquid 500ml"),
    ],
)
def test_finds_products_from_everyday_words(store: Store, words: str, first: str) -> None:
    assert store.find_products(words)[0].name == first


@pytest.mark.integration
@pytest.mark.parametrize("words", ["", "do you have", "caviar", "'; DROP TABLE x; --", "&|!("])
def test_no_match_is_an_empty_list(store: Store, words: str) -> None:
    assert store.find_products(words) == []


@pytest.mark.integration
@pytest.mark.parametrize(
    ("words", "names"),
    [
        ("yogurt", ["Greek yoghurt 1kg"]),
        ("any spagetti left?", ["Spaghetti 500g"]),
        ("beer", ["Beef mince 500g"]),  # wrong, so the caller must not trust these blindly
        ("caviar", []),
        ("", []),
    ],
)
def test_similar_spellings(store: Store, words: str, names: list[str]) -> None:
    assert [product.name for product in store.similar_products(words)] == names


@pytest.mark.integration
def test_number_of_products_is_limited(store: Store) -> None:
    assert len(store.find_products("pantry")) == 5
    assert len(store.find_products("pantry", limit=2)) == 2


@pytest.mark.integration
def test_command_line(
    store: Store,
    data: Dataset,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    here = str(Settings().database_readonly_url).rsplit("/", 1)[0] + f"/{TEST_DATABASE}"
    settings = Settings().model_copy(update={"database_readonly_url": PostgresDsn(here)})
    monkeypatch.setattr(store_module, "get_settings", lambda: settings)

    def run(*words: str) -> list[str]:
        store_module.main(words)
        return capsys.readouterr().out.splitlines()

    customer = data.orders[0].customer_id
    orders = store.recent_orders(customer)
    assert run("orders", f"--customer={customer}") == [describe(one) for one in orders]
    number = orders[0].order_id
    order = store.order(customer, number)
    assert order
    assert len(run("orders", f"--customer={customer}", f"--order={number}")) == 1 + len(order.items)
    other = customer % 20 + 1
    assert run("orders", f"--customer={other}", f"--order={number}") == ["Nothing found."]
    assert run("products", "milk")[0].count("$") == 1
