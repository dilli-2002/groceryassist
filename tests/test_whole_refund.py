"""One large refund from start to finish. Only the AI model's replies are made up."""

import json
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import psycopg
import pytest
from alembic import command
from fastapi.testclient import TestClient
from pydantic import PostgresDsn, SecretStr

from groceryassist import llm
from groceryassist.accounts import save_account
from groceryassist.api import create_app
from groceryassist.config import Settings
from groceryassist.llm import Answer, Message, ToolCall
from tests.database import add_small_store, alembic_config, temporary_database

TEST_DATABASE = "groceryassist_test_whole"
PASSWORD = "made-up-for-this-test"  # noqa: S105

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def database_url() -> Iterator[str]:
    with temporary_database(TEST_DATABASE) as url:
        command.upgrade(alembic_config(url), "head")
        yield url


@pytest.fixture
def store(database_url: str) -> Iterator[TestClient]:
    with psycopg.connect(database_url, autocommit=True) as owner:
        add_small_store(owner, datetime.now(UTC))
        for email in ("a@example.com", "b@example.com"):
            save_account(owner, email, PASSWORD, "customer")
        save_account(owner, "staff@example.com", PASSWORD, "staff")

    def here(url: PostgresDsn) -> PostgresDsn:
        return PostgresDsn(str(url).rsplit("/", 1)[0] + f"/{TEST_DATABASE}")

    real = Settings()
    settings = real.model_copy(
        update={
            # Nothing may need the owner, so its address leads nowhere.
            "database_url": PostgresDsn("postgresql://nobody:none@127.0.0.1:1/none"),
            "database_readonly_url": here(real.database_readonly_url),
            "database_refunds_url": here(real.database_refunds_url),
            "database_staff_url": here(real.database_staff_url),
            "database_chats_url": here(real.database_chats_url),
            "sign_in_secret": SecretStr("test-secret-that-is-long-enough-123"),
            "llm_models": ["ollama_chat/made-up"],
            "llm_check_models": ["ollama_chat/made-up"],
        }
    )
    with TestClient(create_app(settings)) as client:
        yield client


def made_up_model(
    model: str,
    messages: list[Message],
    settings: Settings,
    answer_format: object = None,
    tools: object = (),
    on_text: object = None,
) -> Answer:
    """Asks for a tool, then repeats what the tool said, so the replies hold real facts."""
    if answer_format:  # the check before the agent
        return Answer('{"kind": "normal"}', model, 1, 1, 0.1)
    if messages[-1]["role"] == "tool":
        return Answer(messages[-1]["content"], model, 1, 1, 0.1)
    name: str
    given: dict[str, Any]
    if "refund" in messages[-1]["content"]:
        salmon = [{"name": "Salmon", "quantity": 4}]
        name = "request_refund"
        given = {"order_id": 7, "reason": "damaged_item", "items": salmon}
    else:
        name, given = "order_details", {"order_id": 7}
    return Answer("", model, 1, 1, 0.1, (ToolCall("one", name, json.dumps(given)),))


def sign_in(client: TestClient, name: str) -> dict[str, str]:
    response = client.post("/v1/sign-in", data={"username": name, "password": PASSWORD})
    assert response.status_code == 200
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def chat(client: TestClient, who: dict[str, str], message: str, **more: str) -> dict[str, Any]:
    response = client.post("/v1/chat", json={"message": message, **more}, headers=who)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


@pytest.mark.parametrize(("choice", "status"), [("approve", "paid"), ("decline", "declined")])
def test_a_large_refund_from_sign_in_to_decision(
    store: TestClient, monkeypatch: pytest.MonkeyPatch, choice: str, status: str
) -> None:
    monkeypatch.setattr(llm, "ask_model", made_up_model)
    mei, tom, staff = (sign_in(store, f"{name}@example.com") for name in ("a", "b", "staff"))

    # The customer explains, then asks. $50 is too much for the code to approve by itself.
    first = chat(store, mei, "All 4 salmon were off. Call me on 0412 345 678")
    assert first["refunds"] == []
    same_chat = {"conversation_id": first["conversation_id"]}
    asked = chat(store, mei, "Yes, refund them please", **same_chat)
    [refund] = asked["refunds"]
    assert (refund["amount"], refund["status"]) == ("50.00", "waiting")
    assert "needs a person" in asked["reply"]

    # Asking again does not add a second refund. Nor can another customer ask.
    assert chat(store, mei, "refund the salmon", **same_chat)["refunds"] == []
    assert chat(store, tom, "refund the salmon")["refunds"] == []

    # Staff see the whole chat in the customer's words, without the phone number.
    [waiting] = store.get("/v1/refunds/waiting", headers=staff).json()
    assert waiting["refund_id"] == refund["refund_id"]
    assert waiting["message"] == (
        "All 4 salmon were off. Call me on [phone number]\nYes, refund them please"
    )
    decided = store.post(
        f"/v1/refunds/{refund['refund_id']}/decision", json={"decision": choice}, headers=staff
    )
    assert decided.status_code == 200

    # The same chat now tells the customer, and nobody else.
    news = chat(store, mei, "any news?", **same_chat)
    assert f"Refund of $50.00 for damaged_item: {status}" in news["reply"]
    assert "no order 7" in chat(store, tom, "any news about order 7?")["reply"]


def test_no_model_saves_nothing(store: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_: object) -> Answer:
        raise llm.UnusableAnswerError("empty answer")

    monkeypatch.setattr(llm, "ask_model", broken)
    who = sign_in(store, "a@example.com")
    response = store.post("/v1/chat", json={"message": "refund the salmon"}, headers=who)
    assert response.status_code == 503
    staff = sign_in(store, "staff@example.com")
    assert store.get("/v1/refunds/waiting", headers=staff).json() == []
