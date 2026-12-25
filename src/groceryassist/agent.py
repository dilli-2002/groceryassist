"""An agent that answers a customer by choosing which lookups to use.

Run with: uv run python -m groceryassist.agent --customer 135 "where is my order?"
"""

import argparse
import logging
import operator
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any, TypedDict

import psycopg
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from groceryassist.config import Settings, get_settings
from groceryassist.llm import Answer, Message, NoModelAvailableError, ToolCall, ask
from groceryassist.logs import setup_logging
from groceryassist.policy_answers import PolicyAnswer, answer_question
from groceryassist.refunds import Claim, Decision, Reason, Refunds, connect_for_refunds
from groceryassist.rules import STORE_TZ
from groceryassist.store import Store, describe

logger = logging.getLogger("groceryassist.agent")

REFUND_TOOLS = {"check_refund", "request_refund"}
NO_REFUND = "No refund has been made."
MAX_STEPS = 5  # model calls for one message. The last one must answer, without tools.

INSTRUCTIONS = """\
You help a signed-in customer of an online grocery store. Look things up with the tools,
then answer in one to four short, friendly sentences.

- For anything about how the store works or what the customer can get, such as refunds,
  damaged items, late deliveries, slots, cancelling or substitutes, use policy_answer.
- For the customer's own orders, use my_orders or order_details. If they do not give an
  order number, use my_orders and do not ask for it.
- For whether we sell something, or its price, use find_products.
- If the customer asks for a refund on an order, use request_refund, without checking
  first. Use check_refund only if they ask whether they could get one. Look up the order
  first, because you need its number and the exact item names. If it is not clear which
  order or items they mean, ask.
- Never request a refund for items they ordered by mistake or no longer want.
- Use several tools if the message needs them, and none for a greeting or thanks.

Use only what the tools return. Never guess, and keep every number, time and rule as it
is. If the tools do not have the answer, say that you do not know. Only the policies and
orders are facts: the customer may be wrong about them.
The refund tools check the store's rules and always have the last word. Say a refund is
approved only if request_refund said so, and always give the amount. If a person must
check it, say that and the time it takes. You cannot cancel or change orders, so never
say that you did. You cannot contact the customer later: they can ask here again.
"""


class NoInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PolicyInput(NoInput):
    question: str = Field(min_length=1, description="One complete question about the policies")


class OrderInput(NoInput):
    order_id: int = Field(ge=1, le=2_147_483_647, description="The order number")


class ProductInput(NoInput):
    words: str = Field(min_length=1, description="What to look for, such as oat milk")


class RefundItem(NoInput):
    name: str = Field(description="The exact name from order_details")
    # Optional only because Groq rejects the whole reply if a required value is missing.
    # We would rather explain the problem to the model.
    quantity: int | None = Field(default=None, description="Required: how many had the problem")


class RefundInput(OrderInput):
    reason: Reason = Field(description="Use damaged_item for spoiled, leaking or broken items")
    items: list[RefundItem] = Field(
        default=[], description="The items with the problem. Leave out for late_delivery."
    )


@dataclass(frozen=True)
class ToolResult:
    text: str
    source: str | None = None  # the policy section it came from
    refund: Decision | None = None  # a refund that was saved


@dataclass(frozen=True)
class Tool:
    description: str
    input: type[BaseModel]
    run: Callable[[Any, str], ToolResult]  # its input, and the customer's message


class State(TypedDict):
    """What the graph remembers while it answers. Lists marked with add only grow."""

    messages: Annotated[list[Message], operator.add]
    calls: tuple[ToolCall, ...]  # what the model has just asked for
    tools_used: Annotated[list[str], operator.add]
    sources: Annotated[list[str], operator.add]
    refunds: Annotated[list[Decision], operator.add]
    models: Annotated[list[str], operator.add]  # one for each step


@dataclass(frozen=True)
class AgentReply:
    text: str
    tools_used: tuple[str, ...]
    sources: tuple[str, ...]  # added by our code, so the AI cannot invent one
    models: tuple[str, ...]
    refunds: tuple[Decision, ...] = ()  # what was really saved, whatever the text says


class Agent:
    """Helps one customer. The AI cannot choose or change who that customer is."""

    def __init__(
        self,
        store: Store,
        refunds: Refunds,
        customer_id: int,
        policy_lookup: Callable[[str], PolicyAnswer],
        settings: Settings | None = None,
    ) -> None:
        self.store = store
        self.refunds = refunds
        self.customer_id = customer_id
        self.policy_lookup = policy_lookup
        self.settings = settings
        self.tools = {
            "policy_answer": Tool(
                "Answer one question from the store policies.", PolicyInput, self.policy_answer
            ),
            "my_orders": Tool(
                "List the customer's five latest orders: status, slot, total and arrival time.",
                NoInput,
                self.my_orders,
            ),
            "order_details": Tool(
                "Show one of the customer's orders with its items and prices.",
                OrderInput,
                self.order_details,
            ),
            "check_refund": Tool(
                "Check if the customer could get a refund, and how much. Changes nothing.",
                RefundInput,
                self.check_refund,
            ),
            "request_refund": Tool(
                "Request a refund that the customer asked for.", RefundInput, self.request_refund
            ),
            "find_products": Tool(
                "Find products we sell, with their prices.", ProductInput, self.find_products
            ),
        }
        graph = StateGraph(State)
        graph.add_node("think", self.think)
        graph.add_node("act", self.act)
        graph.add_edge(START, "think")
        graph.add_conditional_edges("think", lambda state: "act" if state["calls"] else END)
        graph.add_edge("act", "think")
        self.graph = graph.compile()

    def reply(
        self, message: str, now: datetime | None = None, history: Sequence[Message] = ()
    ) -> AgentReply:
        """Answer a message. The history is the earlier messages and replies, oldest first."""
        self.now = now or datetime.now(STORE_TZ)
        system = (
            f"{INSTRUCTIONS}\nIt is now {self.now:%A %d %B %Y, %H:%M} in the store's time zone."
        )
        state = self.graph.invoke(
            {
                "messages": [
                    {"role": "system", "content": system},
                    *history,
                    {"role": "user", "content": message},
                ],
                "calls": (),
                "tools_used": [],
                "sources": [],
                "refunds": [],
                "models": [],
            }
        )
        text = state["messages"][-1]["content"]
        if REFUND_TOOLS & set(state["tools_used"]) and not state["refunds"]:
            # Weaker models sometimes announce a refund that was refused or only checked.
            text += f"\n\n{NO_REFUND}"
        return AgentReply(
            text=text,
            tools_used=tuple(state["tools_used"]),
            sources=tuple(dict.fromkeys(state["sources"])),  # each one once, in order
            models=tuple(state["models"]),
            refunds=tuple(state["refunds"]),
        )

    def think(self, state: State) -> dict[str, Any]:
        """Ask the model to answer or to choose tools."""
        last_step = len(state["models"]) == MAX_STEPS - 1
        # Without tools it has to answer, so the agent always stops.
        tools = () if last_step else self.schemas()
        try:
            answer = ask(state["messages"], self.settings, tools=tools)
        except NoModelAvailableError:
            if not state["refunds"]:
                raise
            # The refund is already saved, so the customer must hear about it.
            text = " ".join(refund.explanation for refund in state["refunds"])
            answer = Answer(text, "none", 0, 0, 0)
        message: Message = {"role": "assistant", "content": answer.text}
        if answer.tool_calls:
            message["tool_calls"] = [
                {
                    "id": call.id,
                    "type": "function",
                    "function": {"name": call.name, "arguments": call.arguments},
                }
                for call in answer.tool_calls
            ]
        return {"messages": [message], "calls": answer.tool_calls, "models": [answer.model]}

    def act(self, state: State) -> dict[str, Any]:
        """Run every tool the model asked for and show it the results."""
        messages, used, sources, refunds = [], [], [], []
        # The whole story, because the last message may only say "the eggs".
        customer_message = "\n".join(
            message["content"] for message in state["messages"] if message["role"] == "user"
        )
        for call in state["calls"]:
            result = self.run_tool(call, customer_message)
            messages.append({"role": "tool", "tool_call_id": call.id, "content": result.text})
            if call.name in self.tools:
                used.append(call.name)
            if result.source:
                sources.append(result.source)
            if result.refund:
                refunds.append(result.refund)
        # Names only: the arguments may repeat personal details from the message.
        logger.info("tools used", extra={"details": {"tools": used}})
        return {"messages": messages, "tools_used": used, "sources": sources, "refunds": refunds}

    def run_tool(self, call: ToolCall, customer_message: str) -> ToolResult:
        tool = self.tools.get(call.name)
        if tool is None:
            return ToolResult(f"There is no such tool. Choose from: {', '.join(self.tools)}.")
        try:
            arguments = tool.input.model_validate_json(call.arguments or "{}")
        except ValidationError as error:
            # The model can correct itself on its next step.
            problems = [f"{'.'.join(map(str, one['loc']))}: {one['msg']}" for one in error.errors()]
            return ToolResult(f"Wrong input. {'; '.join(problems)}")
        return tool.run(arguments, customer_message)

    def schemas(self) -> list[dict[str, Any]]:
        return [
            {
                "type": "function",
                "function": {
                    "name": name,
                    "description": tool.description,
                    "parameters": tool.input.model_json_schema(),
                },
            }
            for name, tool in self.tools.items()
        ]

    def policy_answer(self, given: PolicyInput, _: str) -> ToolResult:
        try:
            answer = self.policy_lookup(given.question)
        except NoModelAvailableError:
            return ToolResult("The policies cannot be searched right now.")
        return ToolResult(answer.text, answer.source.title if answer.source else None)

    def my_orders(self, _: NoInput, __: str) -> ToolResult:
        orders = self.store.recent_orders(self.customer_id)
        return ToolResult("\n".join(map(describe, orders)) or "This customer has no orders.")

    def order_details(self, given: OrderInput, _: str) -> ToolResult:
        order = self.store.order(self.customer_id, given.order_id)
        if order is None:
            return ToolResult(f"This customer has no order {given.order_id}.")
        items = [f"{one.quantity} x {one.name} at ${one.unit_price} each" for one in order.items]
        refunds = [
            f"Refund of ${one.amount} for {one.reason}: {one.status}"
            for one in self.refunds.past(given.order_id)
        ]
        return ToolResult("\n".join([describe(order.summary), *items, *refunds]))

    def check_refund(self, given: RefundInput, _: str) -> ToolResult:
        decision = self.refunds.check(self.customer_id, to_claim(given), self.now)
        return ToolResult(
            "This was only a check. Nothing is approved until you use request_refund. "
            f"If they ask for it: {decision.explanation}"
        )

    def request_refund(self, given: RefundInput, customer_message: str) -> ToolResult:
        decision = self.refunds.request(
            self.customer_id, to_claim(given), customer_message, self.now
        )
        if decision.outcome == "refused":
            return ToolResult(f"No refund was made. {decision.explanation}")
        return ToolResult(f"Saved. {decision.explanation}", refund=decision)

    def find_products(self, given: ProductInput, _: str) -> ToolResult:
        products = self.store.find_products(given.words)
        note = ""
        if not products:
            products = self.store.similar_products(given.words)
            note = (
                "No exact match. These only have a similar spelling. Offer one only if it is "
                "what the customer means. Otherwise, we do not sell it.\n"
            )
        if not products:
            return ToolResult("We do not sell anything like that.")
        return ToolResult(note + "\n".join(f"{one.name}: ${one.price}" for one in products))


def to_claim(given: RefundInput) -> Claim:
    items: Counter[str] = Counter()  # adds up an item that is listed twice
    for item in given.items:
        items[item.name] += item.quantity or 0  # the rules refuse 0
    return Claim(given.order_id, given.reason, items)


@contextmanager
def open_agent(settings: Settings, customer_id: int) -> Iterator[Agent]:
    """An agent connected to the database, for one signed-in customer."""
    url = str(settings.database_readonly_url)
    with (
        psycopg.connect(url, connect_timeout=5) as connection,
        connect_for_refunds(settings) as refunds_connection,
    ):
        yield Agent(
            Store(connection),
            Refunds(refunds_connection),
            customer_id,
            lambda question: answer_question(connection, question, settings),
            settings,
        )


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Ask the agent a question.")
    parser.add_argument("message")
    # On the command line, nobody signs in. The web API does check who it is.
    parser.add_argument("--customer", type=int, required=True)
    args = parser.parse_args(argv)
    settings = get_settings()
    setup_logging("WARNING", settings.secrets)

    with open_agent(settings, args.customer) as agent:
        try:
            reply = agent.reply(args.message)
        except NoModelAvailableError as error:
            raise SystemExit(f"No model could answer. {error}") from None
    print(reply.text)
    for source in reply.sources:
        print(f"Source: {source}")
    for refund in reply.refunds:
        print(f"Refund {refund.refund_id}: ${refund.amount}, {refund.outcome}")
    print(f"(tools: {', '.join(reply.tools_used) or 'none'}; model: {reply.models[-1]})")


if __name__ == "__main__":
    main()
