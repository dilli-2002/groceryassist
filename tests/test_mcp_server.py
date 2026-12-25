"""Connects the way an AI app does. No AI requests are spent."""

import asyncio
import os
import sys
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import psycopg
import pytest
from alembic import command
from mcp import Client, StdioServerParameters
from mcp.server import MCPServer
from mcp.types import CallToolResult, TextContent

from groceryassist import mcp_server
from groceryassist.config import Settings
from groceryassist.mcp_server import create_server
from groceryassist.policy_search import Match, Section
from tests.database import add_small_store, alembic_config, temporary_database

TEST_DATABASE = "groceryassist_test_mcp"
NOWHERE = "postgresql://nobody:hidden@127.0.0.1:1/none"
EGGS = {"order_id": 7, "reason": "damaged_item", "items": [{"name": "Eggs", "quantity": 1}]}


def call(server: MCPServer | StdioServerParameters, tool: str, **given: Any) -> CallToolResult:
    async def run() -> CallToolResult:
        async with Client(server) as client:
            return await client.call_tool(tool, given)

    return asyncio.run(run())


def text(result: CallToolResult) -> str:
    [content] = result.content
    assert isinstance(content, TextContent)
    return content.text


def test_shares_only_lookups_for_a_fixed_customer() -> None:
    async def run() -> Any:
        async with Client(create_server(NOWHERE, 1)) as client:
            return (await client.list_tools()).tools

    tools = asyncio.run(run())
    assert {tool.name for tool in tools} == {
        "search_policies",
        "my_orders",
        "order_details",
        "find_products",
        "check_refund",
    }
    for tool in tools:
        assert tool.annotations.read_only_hint
        assert "customer" not in str(tool.input_schema["properties"])


def test_missing_database_gives_a_clear_error() -> None:
    result = call(create_server(NOWHERE, 1), "my_orders")
    assert result.is_error
    assert text(result).endswith("The store is not available. Try again soon.")
    assert "127.0.0.1" not in text(result)


@pytest.mark.parametrize(
    ("tool", "given"),
    [
        ("order_details", {"order_id": 0}),
        ("find_products", {"words": ""}),
        ("check_refund", {**EGGS, "reason": "bored"}),
        ("check_refund", {**EGGS, "items": [{"name": "Eggs", "quantity": 0}]}),
        ("request_refund", EGGS),
    ],
)
def test_wrong_input_is_refused(tool: str, given: dict[str, Any]) -> None:
    try:
        result = call(create_server(NOWHERE, 1), tool, **given)
    except Exception as error:  # an unknown tool may be a protocol error
        assert "request_refund" in str(error)  # noqa: PT017
        return
    assert result.is_error
    assert "not available" not in text(result)  # refused before reaching the database


@pytest.fixture(scope="module")
def database_url() -> Iterator[str]:
    with temporary_database(TEST_DATABASE) as url:
        command.upgrade(alembic_config(url), "head")
        with psycopg.connect(url, autocommit=True) as owner:
            add_small_store(owner, datetime.now(UTC))
        yield url


@pytest.fixture(scope="module")
def readonly_url(database_url: str) -> str:
    return str(Settings().database_readonly_url).rsplit("/", 1)[0] + f"/{TEST_DATABASE}"


@pytest.mark.integration
def test_customer_sees_only_their_own_orders(readonly_url: str) -> None:
    mei, tom = create_server(readonly_url, 1), create_server(readonly_url, 2)
    assert "Order 7: delivered" in text(call(mei, "my_orders"))
    assert "3 x Eggs at $6.40 each" in text(call(mei, "order_details", order_id=7))
    assert text(call(tom, "my_orders")) == "This customer has no orders."
    assert text(call(tom, "order_details", order_id=7)) == "This customer has no order 7."
    assert "$6.40" not in text(call(tom, "check_refund", **EGGS))


@pytest.mark.integration
def test_products(readonly_url: str) -> None:
    server = create_server(readonly_url, 1)
    assert text(call(server, "find_products", words="egg")) == "Eggs: $9.99"


@pytest.mark.integration
def test_checking_a_refund_saves_nothing(readonly_url: str, database_url: str) -> None:
    result = text(call(create_server(readonly_url, 1), "check_refund", **EGGS))
    assert "$6.40" in result
    assert result.startswith("This was only a check. No refund has been requested or made.")
    twice = {**EGGS, "items": EGGS["items"] * 2}  # type: ignore[operator]
    assert "$12.80" in text(call(create_server(readonly_url, 1), "check_refund", **twice))
    with psycopg.connect(database_url) as owner:
        assert owner.execute("SELECT count(*) FROM refunds").fetchone() == (0,)


@pytest.mark.integration
def test_policies(readonly_url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    server = create_server(readonly_url, 1)
    monkeypatch.setattr(mcp_server, "search", lambda *_: [])
    assert text(call(server, "search_policies", question="late?")) == "No policies found."
    late = Match(Section("Late deliveries", "What you get", "10% back."), 0.9)
    monkeypatch.setattr(mcp_server, "search", lambda *_: [late])
    found = text(call(server, "search_policies", question="late?"))
    assert found == "## Late deliveries: What you get\n10% back."


@pytest.mark.integration
def test_starts_as_a_program(readonly_url: str) -> None:
    program = StdioServerParameters(
        command=sys.executable,
        args=["-m", "groceryassist.mcp_server", "--customer", "1"],
        env={**os.environ, "DATABASE_READONLY_URL": readonly_url},
    )
    assert "Order 7: delivered" in text(call(program, "my_orders"))
