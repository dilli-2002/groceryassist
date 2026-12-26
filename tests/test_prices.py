from decimal import Decimal

from groceryassist.config import Settings
from groceryassist.llm import Answer, count_answers, is_local, total_cost
from groceryassist.prices import PRICES, cost


def test_cost() -> None:
    assert cost("groq/openai/gpt-oss-120b", 1_000_000, 0) == Decimal("0.33")
    assert cost("groq/openai/gpt-oss-120b", 0, 1_000_000) == Decimal("0.71")
    assert cost("ollama_chat/llama3.2:3b", 5000, 5000) == 0


def test_unknown_price_is_not_free() -> None:
    assert cost("new/model", 1, 1) is None
    known = Answer("", "groq/openai/gpt-oss-20b", 1_000_000, 0, 0.1)
    assert total_cost([known, known]) == Decimal("0.34")
    assert total_cost([known, Answer("", "new/model", 1, 1, 0.1)]) is None


def test_every_groq_model_has_a_price() -> None:
    fields = Settings.model_fields
    models = {*fields["llm_models"].default, *fields["llm_check_models"].default}
    assert {one for one in models if one.startswith("groq")} <= set(PRICES)
    assert any(map(is_local, models))


def test_counting_starts_empty() -> None:
    with count_answers() as answers:
        assert answers == []
