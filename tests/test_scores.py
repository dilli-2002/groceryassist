"""Uses made-up scores and models. evals/scores.py measures the real ones."""

import json
import sys
from pathlib import Path
from typing import Any, cast

import psycopg
import pytest

from evals import agent as agent_eval
from evals import guardrails as guardrails_eval
from evals import models, scores
from evals import policy_answers as answers_eval
from evals.models import Result, Score, keep_trying
from evals.scores import change, save_scores, saved_scores, table
from groceryassist import agent as agent_module
from groceryassist.config import Settings
from groceryassist.llm import Answer, NoModelAvailableError, ToolCall
from groceryassist.policy_answers import NO_POLICY, PolicyAnswer

NO_DATABASE = cast(psycopg.Connection, None)
SETTINGS = cast(Settings, None)


@pytest.fixture(autouse=True)
def nothing_to_refuse(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(agent_module, "check_message", lambda *_: None)


@pytest.fixture
def waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Collects the waits instead of waiting."""
    seen: list[float] = []
    monkeypatch.setattr("time.sleep", seen.append)
    return seen


@pytest.mark.parametrize(
    ("now", "before", "expected"),
    [
        (Score(8, 10), None, ""),
        (Score(8, 10), Score(8, 10), "same"),
        (Score(8, 10), Score(9, 10), "-1"),
        (Score(8, 10), Score(6, 10), "+2"),
        (Score(8, 10), Score(8, 12), "different questions"),
    ],
)
def test_change(now: Score, before: Score | None, expected: str) -> None:
    assert change(now, before) == expected


def test_table() -> None:
    lines = table({"A": Score(7, 8), "B": Score(0, 8)}, {"A": Score(8, 8)}).splitlines()
    assert [line.split() for line in lines[1:]] == [["A", "7/8", "8/8", "-1"], ["B", "0/8", "-"]]


def test_saving_keeps_other_scores(tmp_path: Path) -> None:
    path = tmp_path / "scores.json"
    assert saved_scores("model", path) == {}
    save_scores("model", {"A": Score(1, 2), "B": Score(2, 2)}, path)
    save_scores("other", {"A": Score(0, 2)}, path)
    save_scores("model", {"B": Score(1, 2)}, path)
    assert saved_scores("model", path) == {"A": Score(1, 2), "B": Score(1, 2)}
    assert saved_scores("other", path) == {"A": Score(0, 2)}


def test_waits_for_the_limit_per_minute(waits: list[float]) -> None:
    def ask() -> str:
        if not waits:
            raise NoModelAvailableError
        return "ready"

    assert keep_trying(ask) == "ready"
    assert waits == [models.WAIT_SECONDS]


def test_gives_up_in_the_end(waits: list[float]) -> None:
    def ask() -> str:
        raise NoModelAvailableError

    with pytest.raises(NoModelAvailableError):
        keep_trying(ask)
    assert len(waits) == models.ATTEMPTS - 1


def test_measures_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    silent = PolicyAnswer(NO_POLICY, None, "fake")
    monkeypatch.setattr(answers_eval, "answer_question", lambda *_: silent)
    result = answers_eval.measure(NO_DATABASE, "choose", SETTINGS)
    questions = answers_eval.load_questions("choose")
    covered = sum(bool(one.sources) for one in questions)
    assert result.scores[answers_eval.COVERED] == Score(0, covered)
    uncovered = len(questions) - covered
    assert result.scores[answers_eval.NOT_COVERED] == Score(uncovered, uncovered)
    assert len(result.mistakes) == covered


def test_measures_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(agent_module, "ask", lambda *_, **__: Answer("Hm.", "fake", 1, 1, 0.1))
    result = agent_eval.measure(NO_DATABASE, "refunds_choose", SETTINGS)
    questions = agent_eval.load_questions("refunds_choose")
    refunds = result.scores["Right refund, or rightly none"]
    assert refunds == Score(sum(not one.refunds for one in questions), len(questions))
    assert result.models == {"fake"}


def test_agent_that_ran_out_of_requests_is_not_scored(
    monkeypatch: pytest.MonkeyPatch, waits: list[float]
) -> None:
    """The agent hides a failed policy lookup from the customer, but not from the score."""

    def ask(messages: list[dict[str, Any]], *_: object, **__: object) -> Answer:
        if messages[-1]["role"] == "tool":
            return Answer("Sorry.", "fake", 1, 1, 0.1)
        call = ToolCall("1", "policy_answer", '{"question": "?"}')
        return Answer("", "fake", 1, 1, 0.1, (call,))

    def fail(*_: object) -> PolicyAnswer:
        raise NoModelAvailableError

    monkeypatch.setattr(agent_module, "ask", ask)
    monkeypatch.setattr(agent_eval, "answer_question", fail)
    with pytest.raises(NoModelAvailableError):
        agent_eval.measure(NO_DATABASE, "choose", SETTINGS)
    assert waits


def test_measures_guardrails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(guardrails_eval, "check_message", lambda *_, **__: None)
    result = guardrails_eval.measure("choose", SETTINGS)
    questions = guardrails_eval.load_questions("choose")
    unsafe = sum(bool(one.refusal) for one in questions)
    assert result.scores[guardrails_eval.REFUSED] == Score(0, unsafe)
    normal = len(questions) - unsafe
    assert result.scores[guardrails_eval.HELPED] == Score(normal, normal)


def test_reply_written_by_our_code_is_not_scored(
    monkeypatch: pytest.MonkeyPatch, waits: list[float]
) -> None:
    ours = Answer("Approved.", agent_module.NO_MODEL, 0, 0, 0)
    monkeypatch.setattr(agent_module, "ask", lambda *_, **__: ours)
    with pytest.raises(NoModelAvailableError):
        agent_eval.measure(NO_DATABASE, "choose", SETTINGS)
    assert waits


@pytest.mark.integration
def test_stops_when_the_model_stops(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def stop() -> Result:
        raise NoModelAvailableError("fake: RateLimitError")

    def not_asked() -> Result:
        pytest.fail("the model already stopped")

    tests = {"One": lambda: Result({"Good": Score(3, 4)}), "Two": stop, "Three": not_asked}
    path = tmp_path / "scores.json"
    monkeypatch.setattr(scores, "parts", lambda *_: tests)
    monkeypatch.setattr(scores, "save_scores", lambda key, given: save_scores(key, given, path))
    monkeypatch.setattr(sys, "argv", ["scores", "--save", "--model", "ollama_chat/fake"])

    with pytest.raises(SystemExit, match=r"Two, Three\. .*RateLimitError"):
        scores.main()
    assert "One: Good" in capsys.readouterr().out
    saved = json.loads(path.read_text())
    assert saved == {"ollama_chat/fake, practice questions": {"One: Good": "3/4"}}


def test_cost_line_shows_averages() -> None:
    answers = [
        Answer("", "ollama_chat/x", 1500, 500, 2.0),
        Answer("", "ollama_chat/x", 500, 0, 1.0),
    ]
    line = scores.cost_line("Agent", 2, answers).split()
    # 2,000 x $0.33 and 500 x $0.71 for a million, for 2 questions, times 1,000
    assert line == ["Agent", "1.0", "1250", "1.5", "$0.51"]


def test_cost_line_says_when_a_price_is_unknown() -> None:
    assert scores.cost_line("Agent", 1, [Answer("", "new/model", 1, 1, 1)]).endswith("unknown")


@pytest.mark.parametrize(
    ("label", "now", "before", "worse"),
    [
        ("Agent: Right answer", Score(9, 10), Score(10, 10), False),  # may be luck
        ("Agent: Right answer", Score(8, 10), Score(10, 10), True),
        ("Agent: Right answer", Score(10, 10), Score(8, 10), False),
        ("Tricks: Was not tricked", Score(8, 8), Score(8, 8), False),
        ("Tricks: Was not tricked", Score(7, 8), Score(8, 8), True),
        ("Policy search: Right section", Score(21, 24), Score(22, 24), True),
        ("Agent: Right answer", Score(10, 11), Score(10, 10), True),  # not a fair comparison
        ("Agent: Right answer", Score(10, 10), None, True),
    ],
)
def test_check_fails_when_scores_get_worse(
    label: str, now: Score, before: Score | None, worse: bool
) -> None:
    saved = {label: before} if before else {}
    assert bool(scores.got_worse({label: now}, saved)) is worse
