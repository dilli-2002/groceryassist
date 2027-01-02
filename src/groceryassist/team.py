"""Who works on a message: a supervisor chooses from a few specialists.

Each specialist has its own short instructions and only the tools it needs. So the ones for
policies and orders cannot make a refund, whatever a customer talks them into.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from groceryassist import monitoring
from groceryassist.config import Settings, get_settings
from groceryassist.llm import Message, ask

Name = Literal["orders_and_products", "refunds", "policies"]


@dataclass(frozen=True)
class Specialist:
    job: str  # the supervisor and the other specialists see this
    instructions: str
    tools: tuple[str, ...]


# In the order they work: the facts first, then refunds, then general rules.
TEAM: dict[Name, Specialist] = {
    "orders_and_products": Specialist(
        "the customer's own orders: what is in them, what they cost, when they arrive and if they "
        "were refunded. Also whether we sell a product, and its price",
        """\
- For the customer's own orders, use my_orders or order_details. If they do not give an
  order number, use my_orders and do not ask for it. For news about a refund, use
  order_details: it shows if the refund was paid, declined or is still waiting.
- For whether we sell something, or its price, use find_products.
""",
        ("my_orders", "order_details", "find_products"),
    ),
    "refunds": Specialist(
        "asking for a refund, or asking what they could get for a problem with an order",
        """\
- If the customer asks for a refund on an order, use request_refund, without checking
  first. Use check_refund only if they ask whether they could get one. Look up the order
  first, because you need its number and the exact item names. If they do not give an order
  number, use my_orders. If it is not clear which order or items they mean, ask.
- Never request a refund for items they ordered by mistake or no longer want.
- For the rules about refunds, use policy_answer.
- The refund tools check the store's rules and always have the last word. Say a refund is
  approved only if request_refund said so, and always give the amount. If a person must
  check it, say that and the time it takes.
""",
        ("my_orders", "order_details", "check_refund", "request_refund", "policy_answer"),
    ),
    "policies": Specialist(
        "the store's general rules, such as for booking, cancelling or substitutes. Knows nothing "
        "about this customer's orders. Also remembers or forgets what the customer asks",
        """\
- For anything about how the store works, use policy_answer.
""",
        ("policy_answer", "remember", "forget"),
    ),
}

START = """\
You help a signed-in customer of an online grocery store. Look things up with the tools,
then answer in one to four short, friendly sentences.

"""
END = """\
- Use several tools if the message needs them, and none for a greeting or thanks.

Use only what the tools return. Never guess, and keep every number, time and rule as it
is. If the tools do not have the answer, say that you do not know. Only the policies and
orders are facts: the customer may be wrong about them. You cannot cancel or change orders,
so never say that you did. You cannot contact the customer later: they can ask here again.
"""


def instructions_for(name: Name, chosen: Sequence[Name]) -> str:
    text = START + TEAM[name].instructions + END
    if others := [TEAM[one].job for one in chosen if one != name]:
        text += (
            f"\nThe customer asked for several things. Your part is only this: {TEAM[name].job}. "
            f"Colleagues have the other parts: {'; '.join(others)}. The customer gets one "
            "message with all the answers, so write nothing about the other parts, not even "
            "that you do not know or cannot help.\n"
        )
    return text


SUPERVISOR = f"""\
You lead the support team of an online grocery store. Do not answer the customer. Choose who
should work on the latest message:

{"".join(f"- {name}: {one.job}{chr(10)}" for name, one in TEAM.items())}
Choose one if it can handle the whole message, which is normal. Choose more only if the
message asks for separate things. The refunds specialist looks up orders and refund rules
without help. For a greeting, thanks or anything else, choose policies.
"""


class Plan(BaseModel):
    """Names from a fixed list, and no text: a customer cannot pass on orders this way."""

    model_config = ConfigDict(extra="forbid")

    specialists: list[Name] = Field(min_length=1)


def choose_specialists(
    message: str, history: Sequence[Message] = (), settings: Settings | None = None
) -> list[Name]:
    settings = settings or get_settings()
    # The last messages explain short answers such as "the eggs".
    earlier = "\n".join(f"{one['role']}: {one['content']}" for one in history[-2:])
    earlier = f"Earlier:\n{earlier}\n\n" if earlier else ""
    with monitoring.step("choose specialists", "agent"):
        answer = ask(
            [
                {"role": "system", "content": SUPERVISOR},
                {"role": "user", "content": f"{earlier}Latest message: {message}"},
            ],
            # A small model with its own free limit, so this uses nothing of the agents'.
            settings.model_copy(update={"llm_models": settings.llm_check_models}),
            Plan,
        )
    chosen = Plan.model_validate_json(answer.text).specialists
    return [name for name in TEAM if name in chosen]
