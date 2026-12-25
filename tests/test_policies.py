"""Checks that what we tell customers matches what the code does."""

import re
from pathlib import Path

import pytest

from groceryassist import rules

FOLDER = Path(__file__).parents[1] / "policies"
POLICIES = {path.stem: path.read_text(encoding="utf-8") for path in sorted(FOLDER.glob("*.md"))}


def one_line(name: str) -> str:
    return " ".join(POLICIES[name].split())


def clock(hour: int) -> str:
    return f"{hour % 12 or 12}{'am' if hour < 12 else 'pm'}"


def test_all_policies_exist() -> None:
    assert set(POLICIES) == {
        "refunds",
        "late-deliveries",
        "damaged-missing-wrong-items",
        "substitutions",
        "delivery-slots",
        "cancellations",
    }


@pytest.mark.parametrize("name", POLICIES)
def test_policies_can_be_split_by_heading(name: str) -> None:
    """Each section becomes one search result, so it must be short and named."""
    title, *sections = re.split(r"^## ", POLICIES[name], flags=re.MULTILINE)
    assert re.fullmatch(r"# .+\n\n", title)
    assert len(sections) >= 4

    headings = [section.split("\n", 1)[0] for section in sections]
    assert len(set(headings)) == len(headings)
    for section in sections:
        body = section.split("\n", 1)[1].strip()
        assert 40 < len(body) < 600


def test_refund_limit_matches_the_code() -> None:
    limit = rules.AUTOMATIC_REFUND_LIMIT
    text = one_line("refunds")
    assert f"A refund under ${limit} is approved automatically" in text
    assert f"A refund of ${limit} or more is always checked by a person" in text


def test_no_policy_mentions_an_unknown_amount() -> None:
    known = {f"${rules.AUTOMATIC_REFUND_LIMIT}", f"${rules.LATE_REFUND_MINIMUM}"}
    for name in POLICIES:
        amounts = set(re.findall(r"\$\d+(?:\.\d+)?", POLICIES[name]))
        assert amounts <= known, name


def test_late_refund_matches_the_code() -> None:
    text = one_line("late-deliveries")
    assert f"{rules.LATE_REFUND_RATE:.0%} of the order total" in text
    assert f"minimum of ${rules.LATE_REFUND_MINIMUM}" in text
    assert f"{rules.SLOT_HOURS}-hour slot" in text


def test_slots_match_the_code() -> None:
    text = one_line("delivery-slots")
    *first, last = map(clock, rules.SLOT_STARTS)
    closing = clock(rules.SLOT_STARTS[-1] + rules.SLOT_HOURS)
    assert f"Slots start at {', '.join(first)} and {last}" in text
    assert f"from {first[0]} to {closing} in {rules.SLOT_HOURS}-hour slots" in text
    assert f"up to {rules.MAX_DAYS_AHEAD} days ahead" in text


def test_time_limits_agree_between_policies() -> None:
    everything = " ".join(map(one_line, POLICIES))
    assert set(re.findall(r"(\d+) hours", everything)) == {str(rules.REFUND_HOURS)}
    assert set(re.findall(r"(\w+) on the day before", everything)) == {"10pm"}
