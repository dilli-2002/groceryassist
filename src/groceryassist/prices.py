"""What the AI models cost if we paid. We only use free limits, so this is never a real bill.

LiteLLM has a price list too, but its prices for these models were out of date.
"""

from decimal import Decimal

# US dollars for a million tokens: input, then output.
# From https://console.groq.com/docs/models on 26 December 2026.
PRICES = {
    "groq/openai/gpt-oss-120b": (Decimal("0.33"), Decimal("0.71")),
    "groq/openai/gpt-oss-20b": (Decimal("0.17"), Decimal("0.36")),
    "groq/qwen/qwen3.8-27b": (Decimal("0.80"), Decimal("4.00")),
}
MILLION = 1_000_000


def cost(model: str, input_tokens: int, output_tokens: int) -> Decimal | None:
    """In US dollars. None means we do not know the price, which is not the same as free."""
    if model.startswith("ollama"):  # runs on our own computer
        return Decimal(0)
    if model not in PRICES:
        return None
    for_input, for_output = PRICES[model]
    return (input_tokens * for_input + output_tokens * for_output) / MILLION
