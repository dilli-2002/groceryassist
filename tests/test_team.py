"""The supervisor and the specialists, with made-up model replies."""

from typing import Any

import pytest

from evals.agent import CUSTOMER, NOW, FixedNotes, FixedRefunds
from groceryassist import agent as agent_module
from groceryassist import team
from groceryassist.agent import UNFINISHED, Agent, Progress
from groceryassist.config import Settings
from groceryassist.llm import Answer, NoModelAvailableError
from groceryassist.team import TEAM, Name, choose_specialists, instructions_for
from tests.test_agent import NO_DATABASE, FakeStore, Script, policy_lookup, refund

pytestmark = pytest.mark.usefixtures("nothing_to_refuse")

EGGS = ("request_refund", refund(1002, eggs=1))
MILK = ("find_products", {"words": "oat milk"})


@pytest.fixture
def nothing_to_refuse(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(agent_module, "check_message", lambda *_: None)


@pytest.fixture
def settings() -> Settings:
    return Settings()


@pytest.fixture
def agent(settings: Settings) -> Agent:
    store = FakeStore(NO_DATABASE)
    settings = settings.model_copy(update={"several_agents": True})
    return Agent(store, FixedRefunds(store), CUSTOMER, policy_lookup, settings, FixedNotes())


def choose(patch: pytest.MonkeyPatch, *names: Name) -> None:
    patch.setattr(agent_module, "choose_specialists", lambda *_: list(names))


def offered(script: Script, turn: int) -> set[str]:
    return {one["function"]["name"] for one in script.tools[turn]}


def test_two_specialists_share_a_message(monkeypatch: pytest.MonkeyPatch, agent: Agent) -> None:
    choose(monkeypatch, "orders_and_products", "refunds")
    script = Script(monkeypatch, [MILK], "Oat milk is $3.20.", [EGGS], "You get $6.40 back.")
    seen: list[Progress] = []
    reply = agent.reply("oat milk price? and refund my eggs", NOW, on_progress=seen.append)

    assert reply.text == "Oat milk is $3.20.\n\nYou get $6.40 back."
    assert reply.specialists == ("orders_and_products", "refunds")
    assert reply.tools_used == ("find_products", "request_refund")
    assert [one.outcome for one in reply.refunds] == ["paid"]
    assert offered(script, 0) == set(TEAM["orders_and_products"].tools)
    assert offered(script, 2) == set(TEAM["refunds"].tools)
    # Each one sees the whole message, but not what the others looked up.
    assert [len(messages) for messages in script.sent] == [2, 4, 2, 4]
    # What the customer sees appear is the same as the finished reply.
    last = max(place for place, one in enumerate(seen) if one.kind == "restart")
    words = [one.value for one in seen[last:] if one.kind == "text"]
    assert words == ["Oat milk is $3.20.\n\n", "You", "get", "$6.40", "back."]


def test_parts_are_shown_apart_while_they_arrive(
    monkeypatch: pytest.MonkeyPatch, agent: Agent
) -> None:
    choose(monkeypatch, "orders_and_products", "policies")
    Script(monkeypatch, "First.", "Second.")
    seen: list[Progress] = []
    agent.reply("two things", NOW, on_progress=seen.append)
    assert [one.value for one in seen] == ["First.", "", "First.\n\n", "Second."]


@pytest.mark.parametrize("name", ["orders_and_products", "policies"])
def test_only_the_refund_specialist_can_refund(
    monkeypatch: pytest.MonkeyPatch, agent: Agent, name: Name
) -> None:
    """Even if a tricked model asks for a tool that it was not given."""
    choose(monkeypatch, name)
    script = Script(monkeypatch, [EGGS], "Done.")
    reply = agent.reply("refund my eggs", NOW)
    assert reply.refunds == () and reply.tools_used == ()
    assert script.results()[0].startswith("There is no such tool")


def test_without_a_supervisor_one_agent_does_it_all(
    monkeypatch: pytest.MonkeyPatch, agent: Agent
) -> None:
    def broken(*_: object) -> list[Name]:
        raise NoModelAvailableError("busy")

    monkeypatch.setattr(agent_module, "choose_specialists", broken)
    script = Script(monkeypatch, [MILK, EGGS], "$3.20, and you get $6.40 back.")
    reply = agent.reply("oat milk price? and refund my eggs", NOW)
    assert offered(script, 0) == set(agent.tools) - {"remember", "forget"}
    assert reply.specialists == () and len(reply.refunds) == 1


def test_a_saved_refund_is_reported_if_the_next_specialist_fails(
    monkeypatch: pytest.MonkeyPatch, agent: Agent
) -> None:
    choose(monkeypatch, "refunds", "policies")
    script = Script(monkeypatch, [EGGS], "You get $6.40 back.")

    def ask(*given: Any, **named: Any) -> Answer:
        if len(script.sent) == 2:
            raise NoModelAvailableError("busy")
        return script.ask(*given, **named)

    monkeypatch.setattr(agent_module, "ask", ask)
    reply = agent.reply("refund my eggs, and when can I cancel?", NOW)
    assert reply.text == f"You get $6.40 back.\n\n{UNFINISHED}"
    assert len(reply.refunds) == 1


def test_supervisor_uses_the_small_models_and_the_latest_messages(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    seen: dict[str, Any] = {}

    def ask(messages: Any, settings: Settings, shape: object) -> Answer:
        seen.update(said=messages[1]["content"], models=settings.llm_models)
        return Answer(
            '{"specialists": ["policies", "orders_and_products", "policies"]}', "fake", 1, 1, 0.1
        )

    monkeypatch.setattr(team, "ask", ask)
    history = [{"role": "user", "content": text} for text in ("one", "two", "three")]
    # Each once, in the order of the team, whatever the model says.
    assert choose_specialists("the eggs", history, settings) == ["orders_and_products", "policies"]
    assert seen["models"] == settings.llm_check_models
    assert "one" not in seen["said"] and "two" in seen["said"] and "the eggs" in seen["said"]


def test_specialists_together_have_every_tool(agent: Agent) -> None:
    assert {tool for one in TEAM.values() for tool in one.tools} == set(agent.tools)


def test_instructions_only_name_colleagues_who_work_on_it() -> None:
    assert "Colleagues" not in instructions_for("orders_and_products", ["orders_and_products"])
    both = instructions_for("orders_and_products", ["orders_and_products", "policies"])
    assert TEAM["policies"].job in both and TEAM["refunds"].job not in both
