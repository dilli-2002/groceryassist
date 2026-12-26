"""The refund rules, and the database limits behind them."""

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import psycopg
import pytest
from alembic import command
from psycopg import sql
from psycopg.conninfo import make_conninfo
from pydantic import PostgresDsn

from groceryassist import refunds as refunds_module
from groceryassist.config import Settings
from groceryassist.refunds import (
    Claim,
    PastRefund,
    Refunds,
    decide,
    decide_waiting,
    main,
    matching_items,
    waiting_refunds,
)
from groceryassist.store import Order, OrderItem, OrderSummary
from tests.database import add_small_store, alembic_config, temporary_database

TEST_DATABASE = "groceryassist_test_refunds"
DELIVERED = datetime(2026, 12, 1, 19, 30, tzinfo=UTC)
SOON = DELIVERED + timedelta(hours=1)
CUSTOMER = 1


def make_order(delivered_at: datetime | None = DELIVERED, late: bool = True) -> Order:
    slot_end = DELIVERED - timedelta(minutes=30 if late else 0)
    items = (OrderItem("Eggs", 3, Decimal("6.40")), OrderItem("Salmon", 4, Decimal("12.50")))
    total = sum((item.quantity * item.unit_price for item in items), Decimal(0))  # 69.20
    status = "delivered" if delivered_at else "scheduled"
    start = slot_end - timedelta(hours=2)
    return Order(OrderSummary(7, status, start, slot_end, delivered_at, total), items)


def past(reason: str, amount: str, status: str = "paid", **items: int) -> PastRefund:
    return PastRefund(reason, status, Decimal(amount), items)


def damaged(**items: int) -> Claim:
    return Claim(7, "damaged_item", items)


@pytest.mark.parametrize(
    ("claim", "amount", "outcome"),
    [
        (damaged(Eggs=1), "6.40", "paid"),
        (damaged(Salmon=3, Eggs=1), "43.90", "paid"),
        (damaged(Salmon=4), "50.00", "waiting"),  # exactly the limit needs a person
        (Claim(7, "late_delivery"), "6.92", "paid"),
    ],
)
def test_amounts_and_the_limit(claim: Claim, amount: str, outcome: str) -> None:
    decision = decide(make_order(), [], claim, SOON)
    assert (decision.outcome, decision.amount) == (outcome, Decimal(amount))


def test_small_late_orders_get_the_minimum() -> None:
    order = make_order()
    summary = OrderSummary(
        7, "delivered", DELIVERED, order.summary.slot_end, DELIVERED, Decimal("4.00")
    )
    decision = decide(Order(summary, ()), [], Claim(7, "late_delivery"), SOON)
    assert decision.amount == 1


@pytest.mark.parametrize(
    ("order", "claim", "now", "reason"),
    [
        (None, damaged(Eggs=1), SOON, "no order 7"),
        (make_order(delivered_at=None), damaged(Eggs=1), SOON, "has not been delivered"),
        (make_order(), damaged(Eggs=1), DELIVERED + timedelta(hours=48, seconds=1), "48 hours"),
        (make_order(late=False), Claim(7, "late_delivery"), SOON, "not late"),
        (make_order(), damaged(), SOON, "which items"),
        (make_order(), damaged(Caviar=1), SOON, "not in this order"),
        (make_order(), damaged(Eggs=4), SOON, "Only 3"),
        (make_order(), damaged(Eggs=0), SOON, "1 or more"),
        (make_order(), damaged(Eggs=-1), SOON, "1 or more"),
    ],
)
def test_refused(order: Order | None, claim: Claim, now: datetime, reason: str) -> None:
    decision = decide(order, [], claim, now)
    assert decision.outcome == "refused"
    assert decision.amount == 0
    assert reason in decision.explanation


@pytest.mark.parametrize(
    ("name", "found"),
    [
        ("salmon", ["Salmon fillets 2 pack"]),
        ("Salmon packs", ["Salmon fillets 2 pack"]),
        ("EGG", ["Free range eggs 12 pack"]),
        ("eggs free range", ["Free range eggs 12 pack"]),
        ("milk", ["Oat milk 1L", "Milk 2L"]),
        ("oat milk", ["Oat milk 1L"]),
        ("milk 2l", ["Milk 2L"]),
        ("almond milk", []),
        ("pack", []),
        ("", []),
        ("mon", []),  # only whole words
    ],
)
def test_everyday_names(name: str, found: list[str]) -> None:
    bought = ["Salmon fillets 2 pack", "Free range eggs 12 pack", "Oat milk 1L", "Milk 2L"]
    assert matching_items(name, bought) == found


def test_exact_name_wins() -> None:
    assert matching_items("milk", ["Oat milk 1L", "Milk"]) == ["Milk"]


def test_plurals() -> None:
    assert matching_items("tomato", ["Tomatoes 500g"]) == ["Tomatoes 500g"]
    assert matching_items("strawberries", ["Strawberry jam"]) == ["Strawberry jam"]


def test_unclear_name_is_not_guessed() -> None:
    order = make_order()
    milks = (OrderItem("Oat milk 1L", 1, Decimal(3)), OrderItem("Milk 2L", 1, Decimal(4)))
    asked = decide(replace(order, items=milks), [], damaged(milk=1), SOON)
    assert asked.outcome == "refused"
    assert "Oat milk 1L, Milk 2L" in asked.explanation


def test_two_names_for_one_item_are_added_up() -> None:
    decision = decide(make_order(), [], damaged(salmon=1, Salmon=1), SOON)
    assert decision.items == {"Salmon": 2}
    assert decision.amount == 25
    assert "$25.00 for 2 x Salmon is" in decision.explanation
    assert decide(make_order(), [], damaged(egg=2, Eggs=2), SOON).outcome == "refused"
    assert decide(make_order(), [], damaged(egg=-1, Eggs=2), SOON).outcome == "refused"


def test_last_moment_still_counts() -> None:
    last = DELIVERED + timedelta(hours=48)
    assert decide(make_order(), [], damaged(Eggs=1), last).outcome == "paid"


@pytest.mark.parametrize(
    ("before", "claim", "outcome"),
    [
        # Splitting a large refund: the second part goes to a person.
        ([past("damaged_item", "37.50", Salmon=3)], damaged(Salmon=1), "waiting"),
        ([past("damaged_item", "37.50", Salmon=3)], damaged(Eggs=1), "paid"),
        ([past("damaged_item", "50.00", "waiting", Salmon=4)], damaged(Eggs=1), "waiting"),
        ([past("damaged_item", "50.00", "declined", Salmon=4)], damaged(Eggs=1), "waiting"),
        # The same problem again.
        ([past("damaged_item", "6.40", Eggs=1)], damaged(Eggs=2), "paid"),
        ([past("damaged_item", "6.40", Eggs=1)], damaged(Eggs=3), "refused"),
        ([past("missing_item", "19.20", Eggs=3)], damaged(Eggs=1), "refused"),
        ([past("damaged_item", "50.00", "declined", Salmon=4)], damaged(Salmon=1), "refused"),
        ([past("late_delivery", "6.92")], Claim(7, "late_delivery"), "refused"),
        ([past("late_delivery", "6.92")], damaged(Eggs=1), "paid"),
        # Old refunds do not say which item they were for.
        ([past("damaged_item", "6.40")], damaged(Eggs=1), "waiting"),
        ([past("damaged_item", "6.40")], Claim(7, "late_delivery"), "paid"),
    ],
)
def test_earlier_refunds_count(before: list[PastRefund], claim: Claim, outcome: str) -> None:
    assert decide(make_order(), before, claim, SOON).outcome == outcome


@pytest.fixture(scope="module")
def owner_url() -> Iterator[str]:
    with temporary_database(TEST_DATABASE) as url:
        command.upgrade(alembic_config(url), "head")
        yield url


@pytest.fixture
def owner(owner_url: str) -> Iterator[psycopg.Connection]:
    """The same order as make_order."""
    with psycopg.connect(owner_url, autocommit=True) as connection:
        add_small_store(connection, DELIVERED)
        yield connection


def connect_as_tool() -> psycopg.Connection:
    conninfo = make_conninfo(str(Settings().database_refunds_url), dbname=TEST_DATABASE)
    return psycopg.connect(conninfo, autocommit=True)


@pytest.fixture
def staff(owner: psycopg.Connection) -> Iterator[psycopg.Connection]:
    conninfo = make_conninfo(str(Settings().database_staff_url), dbname=TEST_DATABASE)
    with psycopg.connect(conninfo) as connection:
        yield connection


@pytest.fixture
def refunds(owner: psycopg.Connection) -> Iterator[Refunds]:
    with connect_as_tool() as connection:
        yield Refunds(connection)


def saved(owner: psycopg.Connection) -> list[tuple[object, ...]]:
    return owner.execute(
        "SELECT status, decided_by, amount::text, category, message FROM refunds "
        "JOIN complaints USING (complaint_id) ORDER BY refund_id"
    ).fetchall()


@pytest.mark.integration
def test_small_refund_is_paid_and_saved(owner: psycopg.Connection, refunds: Refunds) -> None:
    decision = refunds.request(CUSTOMER, damaged(Eggs=2), "They broke", SOON)

    assert decision.outcome == "paid"
    assert decision.refund_id and decision.refund_id > 1_000_000
    assert saved(owner) == [("paid", "rule", "12.80", "damaged_item", "They broke")]
    assert refunds.past(7) == [past("damaged_item", "12.80", Eggs=2)]


@pytest.mark.integration
def test_short_names_are_saved_as_the_real_item(
    owner: psycopg.Connection, refunds: Refunds
) -> None:
    refunds.request(CUSTOMER, damaged(egg=2), "They broke", SOON)
    assert refunds.past(7) == [past("damaged_item", "12.80", Eggs=2)]
    # So the same eggs cannot be refunded again under another name.
    assert refunds.request(CUSTOMER, damaged(Eggs=2), "Again", SOON).outcome == "refused"


@pytest.mark.integration
def test_checking_saves_nothing(owner: psycopg.Connection, refunds: Refunds) -> None:
    assert refunds.check(CUSTOMER, damaged(Eggs=1), SOON).outcome == "paid"
    assert saved(owner) == []


@pytest.mark.integration
def test_refused_refund_saves_nothing(owner: psycopg.Connection, refunds: Refunds) -> None:
    assert refunds.request(2, damaged(Eggs=1), "Not mine", SOON).outcome == "refused"
    assert saved(owner) == []


@pytest.mark.integration
@pytest.mark.parametrize(("approve", "status"), [(True, "paid"), (False, "declined")])
def test_large_refund_waits_for_a_person(
    owner: psycopg.Connection,
    staff: psycopg.Connection,
    refunds: Refunds,
    approve: bool,
    status: str,
) -> None:
    refund_id = refunds.request(CUSTOMER, damaged(Salmon=4), "All off", SOON).refund_id
    assert refund_id
    assert saved(owner)[0][:2] == ("waiting", None)
    [waiting] = waiting_refunds(staff)
    assert (waiting.refund_id, waiting.message) == (refund_id, "All off")
    assert waiting.amount == 50

    assert decide_waiting(staff, refund_id, approve)
    assert saved(owner)[0][:2] == (status, "person")
    assert waiting_refunds(staff) == []
    # Nobody can decide twice, or change an automatic refund.
    assert not decide_waiting(staff, refund_id, not approve)
    assert saved(owner)[0][:2] == (status, "person")


@pytest.mark.integration
@pytest.mark.parametrize(("choice", "status"), [("approve", "paid"), ("decline", "declined")])
def test_staff_commands(
    refunds: Refunds,
    owner: psycopg.Connection,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    choice: str,
    status: str,
) -> None:
    here = str(Settings().database_staff_url).rsplit("/", 1)[0] + f"/{TEST_DATABASE}"
    settings = Settings().model_copy(update={"database_staff_url": PostgresDsn(here)})
    monkeypatch.setattr(refunds_module, "get_settings", lambda: settings)
    refund_id = refunds.request(CUSTOMER, damaged(Salmon=4), "All off", SOON).refund_id

    main(["list"])
    listed = f'{refund_id}: $50.00, order 7, damaged_item\n    "All off"\n'
    assert capsys.readouterr().out == listed
    main([choice, str(refund_id)])
    assert saved(owner)[0][:2] == (status, "person")
    with pytest.raises(SystemExit, match="not waiting"):
        main(["approve", str(refund_id)])
    assert saved(owner)[0][:2] == (status, "person")


@pytest.mark.integration
def test_late_delivery_is_saved_once(owner: psycopg.Connection, refunds: Refunds) -> None:
    late = Claim(7, "late_delivery", {})
    assert refunds.request(CUSTOMER, late, "Late!", SOON).outcome == "paid"
    assert refunds.request(CUSTOMER, late, "Late!", SOON).outcome == "refused"
    assert saved(owner) == [("paid", "rule", "6.92", "late_delivery", "Late!")]


@pytest.mark.integration
def test_requests_at_the_same_time_are_added_up(owner: psycopg.Connection) -> None:
    def ask(_: int) -> str:
        with connect_as_tool() as connection:
            tool = Refunds(connection)
            return tool.request(CUSTOMER, damaged(Salmon=1, Eggs=1), "Bad", SOON).outcome

    with ThreadPoolExecutor(4) as pool:
        outcomes = sorted(pool.map(ask, range(4)))
    # 18.90 each: two fit under $50, the third needs a person, and no eggs are left after that.
    assert outcomes == ["paid", "paid", "refused", "waiting"]


@pytest.mark.integration
def test_refunds_need_autocommit(owner_url: str) -> None:
    with psycopg.connect(owner_url) as connection, pytest.raises(ValueError, match="autocommit"):
        Refunds(connection)


@pytest.mark.integration
@pytest.mark.parametrize(
    "query",
    [
        "UPDATE refunds SET status = 'paid'",
        "DELETE FROM refunds",
        "UPDATE orders SET total_amount = 0",
        "INSERT INTO orders SELECT * FROM orders",
        "SELECT * FROM customers",
        "ALTER TABLE refunds DISABLE ROW LEVEL SECURITY",
        "SET ROLE groceryassist",
        # Pretending that a person approved it.
        "INSERT INTO refunds (complaint_id, amount, status, decided_by, requested_at) "
        "VALUES (1, 500, 'paid', 'person', now())",
    ],
)
def test_refund_user_is_limited(refunds: Refunds, query: str) -> None:
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        refunds.connection.execute(sql.SQL(query))


@pytest.mark.integration
@pytest.mark.parametrize(
    "query",
    [
        "UPDATE refunds SET amount = 5000, status = 'paid', decided_by = 'person'",
        "UPDATE refunds SET status = 'paid', decided_by = 'rule'",  # hiding who decided
        "DELETE FROM refunds",
        "INSERT INTO refunds (complaint_id, amount, status, decided_by, requested_at) "
        "VALUES (1, 500, 'paid', 'person', now())",
        "UPDATE complaints SET message = 'changed'",
        "SELECT * FROM customers",
        "SELECT * FROM orders",
    ],
)
def test_staff_user_is_limited(staff: psycopg.Connection, refunds: Refunds, query: str) -> None:
    refunds.request(CUSTOMER, damaged(Salmon=4), "All off", SOON)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        staff.execute(sql.SQL(query))


@pytest.mark.integration
def test_staff_cannot_change_a_finished_refund(
    owner: psycopg.Connection, staff: psycopg.Connection, refunds: Refunds
) -> None:
    refunds.request(CUSTOMER, damaged(Eggs=1), "Broke", SOON)
    # Even without the check in our own query.
    changed = staff.execute("UPDATE refunds SET status = 'declined', decided_by = 'person'")
    staff.commit()
    assert changed.rowcount == 0
    assert saved(owner)[0][:2] == ("paid", "rule")


@pytest.mark.integration
def test_large_automatic_refund_is_refused_by_the_database(refunds: Refunds) -> None:
    with pytest.raises(psycopg.errors.CheckViolation):
        refunds.connection.execute(
            "INSERT INTO refunds (complaint_id, amount, status, decided_by, requested_at) "
            "VALUES (1, 50, 'paid', 'rule', now())"
        )
