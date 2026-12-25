"""What the lookups say. The agent and the MCP server share these, so they never disagree."""

from groceryassist.refunds import Refunds
from groceryassist.store import Store, describe


def orders_text(store: Store, customer_id: int) -> str:
    orders = store.recent_orders(customer_id)
    return "\n".join(map(describe, orders)) or "This customer has no orders."


def order_text(store: Store, refunds: Refunds, customer_id: int, order_id: int) -> str:
    order = store.order(customer_id, order_id)
    if order is None:
        return f"This customer has no order {order_id}."
    items = [f"{one.quantity} x {one.name} at ${one.unit_price} each" for one in order.items]
    past = [
        f"Refund of ${one.amount} for {one.reason}: {one.status}" for one in refunds.past(order_id)
    ]
    return "\n".join([describe(order.summary), *items, *past])


def products_text(store: Store, words: str) -> str:
    products = store.find_products(words)
    note = ""
    if not products:
        products = store.similar_products(words)
        note = (
            "No exact match. These only have a similar spelling. Offer one only if it is "
            "what the customer means. Otherwise, we do not sell it.\n"
        )
    if not products:
        return "We do not sell anything like that."
    return note + "\n".join(f"{one.name}: ${one.price}" for one in products)
