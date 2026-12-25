"""Lets other AI apps look things up for one customer. It cannot change anything.

An AI app starts it with: uv run python -m groceryassist.mcp_server --customer 135
"""

import argparse
import logging
from collections import Counter
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime
from typing import Annotated

import psycopg
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field

from groceryassist.config import get_settings
from groceryassist.logs import setup_logging
from groceryassist.lookups import order_text, orders_text, products_text
from groceryassist.policy_search import search
from groceryassist.refunds import Claim, Reason, Refunds
from groceryassist.rules import STORE_TZ
from groceryassist.store import Store

INSTRUCTIONS = """\
Look things up for one customer of a fictional online grocery store. Use only what the
tools return. Nothing here can make a refund or change an order: the customer must ask in
the store's own chat for that."""

# Tells the AI app that it does not need to ask the person before each lookup.
READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False)

OrderId = Annotated[int, Field(ge=1, le=2_147_483_647, description="The order number")]


class RefundItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(description="The exact name from order_details")
    quantity: int = Field(description="How many had the problem")


def create_server(database_url: str, customer_id: int) -> MCPServer:
    """The customer is fixed here, so no AI app can switch to someone else.

    database_url must be for the read-only user. Then the database refuses changes too.
    """
    # Without a log level, it keeps our own logging, which hides passwords.
    server = MCPServer("GroceryAssist", instructions=INSTRUCTIONS, log_level=None)

    @contextmanager
    def database() -> Iterator[psycopg.Connection]:
        # A new connection each time, because an AI app may keep this running for days.
        try:
            with psycopg.connect(database_url, autocommit=True, connect_timeout=5) as connection:
                yield connection
        except psycopg.OperationalError:
            raise ToolError("The store is not available. Try again soon.") from None

    @server.tool(annotations=READ_ONLY)
    def search_policies(
        question: Annotated[str, Field(min_length=1, max_length=2000)],
    ) -> str:
        """Find the store policies closest to a question. They may not answer it."""
        with database() as connection:
            matches = search(connection, question)
        return "\n\n".join(f"## {match.section.text}" for match in matches) or "No policies found."

    @server.tool(annotations=READ_ONLY)
    def my_orders() -> str:
        """List the customer's five latest orders: status, slot, total and arrival time."""
        with database() as connection:
            return orders_text(Store(connection), customer_id)

    @server.tool(annotations=READ_ONLY)
    def order_details(order_id: OrderId) -> str:
        """Show one of the customer's orders with its items, prices and refunds."""
        with database() as connection:
            return order_text(Store(connection), Refunds(connection), customer_id, order_id)

    @server.tool(annotations=READ_ONLY)
    def find_products(words: Annotated[str, Field(min_length=1, max_length=200)]) -> str:
        """Find products we sell, with their prices."""
        with database() as connection:
            return products_text(Store(connection), words)

    @server.tool(annotations=READ_ONLY)
    def check_refund(order_id: OrderId, reason: Reason, items: Sequence[RefundItem] = ()) -> str:
        """Check if the customer could get a refund, and how much. Requests nothing.

        Use damaged_item for spoiled, leaking or broken items. Leave out the items for
        late_delivery.
        """
        counts: Counter[str] = Counter()  # adds up an item that is listed twice
        for item in items:
            if item.quantity < 1:
                raise ToolError("Every quantity must be 1 or more.")
            counts[item.name] += item.quantity
        with database() as connection:
            decision = Refunds(connection).check(
                customer_id, Claim(order_id, reason, counts), datetime.now(STORE_TZ)
            )
        return (
            "This was only a check. No refund has been requested or made. If the customer "
            f"asks for it in the store's own chat, the answer would be: {decision.explanation}"
        )

    return server


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Share the store's lookups with an AI app.")
    parser.add_argument("--customer", type=int, required=True)
    args = parser.parse_args(argv)
    settings = get_settings()
    # Normal output carries the messages to the AI app, so logs must go to stderr.
    setup_logging("WARNING", settings.secrets)
    logging.getLogger("sentence_transformers").setLevel(logging.WARNING)
    create_server(str(settings.database_readonly_url), args.customer).run("stdio")


if __name__ == "__main__":
    main()
