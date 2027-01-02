"""Uses a made-up agent, so no AI requests are spent."""

import json
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import jwt
import psycopg
import pytest
from alembic import command
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from psycopg.conninfo import make_conninfo
from pydantic import PostgresDsn, SecretStr

from groceryassist import api
from groceryassist.accounts import save_account
from groceryassist.agent import Agent, AgentReply, OnProgress, Progress
from groceryassist.api import (
    MESSAGES_PER_HOUR,
    SIGN_IN_LASTS,
    SIGN_INS_PER_15_MINUTES,
    create_app,
)
from groceryassist.config import Settings
from groceryassist.llm import Message, NoModelAvailableError
from groceryassist.notes import Notes
from groceryassist.refunds import Claim, Decision, Refunds
from tests.database import add_small_store, alembic_config, temporary_database
from tests.fakes import MemoryChats, MemoryLimiter, NoAccounts

TEST_DATABASE = "groceryassist_test_api"
SECRET = "test-secret-that-is-long-enough-123"  # noqa: S105
STAFF_EMAIL = "staff@example.com"
CUSTOMER_PASSWORD = "customer-test"  # noqa: S105
STAFF_PASSWORD = "staff-test-only"  # noqa: S105
NOWHERE = PostgresDsn("postgresql://nobody:none@127.0.0.1:1/none")


class FakeAgent:
    """Remembers what it was asked."""

    asked: list[tuple[int, str, list[Message]]] = []

    def __init__(self, customer_id: int, notes: Notes) -> None:
        self.customer_id = customer_id
        self.notes = notes

    def reply(
        self, message: str, history: Sequence[Message], on_progress: OnProgress | None = None
    ) -> AgentReply:
        self.asked.append((self.customer_id, message, list(history)))
        if message == "busy":
            raise NoModelAvailableError("groq: secret details")
        if message == "crash":
            raise ValueError("secret details")
        if on_progress:
            on_progress(Progress("tool", "my_orders"))
            on_progress(Progress("text", "You\nsaid"))
        made = (Decision("paid", "", Decimal("6.40"), 1000001),) if "refund" in message else ()
        remembered = (message,) if "remember" in message and self.notes.add(message) else ()
        return AgentReply(
            f"You said {message}", (), ("Refunds: Rule",), ("fake",), made, remembered=remembered
        )


@contextmanager
def open_fake_agent(_: Settings, customer_id: int, notes: Notes) -> Iterator[Agent]:
    yield cast(Agent, FakeAgent(customer_id, notes))


def make_settings(**changes: Any) -> Settings:
    given = {
        "sign_in_secret": SecretStr(SECRET),
        "database_url": NOWHERE,
        "database_readonly_url": NOWHERE,
        "database_refunds_url": NOWHERE,
        "database_staff_url": NOWHERE,
        "database_chats_url": NOWHERE,
    }
    return Settings.model_construct(**{**given, **changes})


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr(api, "Chats", MemoryChats)
    monkeypatch.setattr(api, "Limiter", MemoryLimiter)
    monkeypatch.setattr(api, "Accounts", NoAccounts)
    FakeAgent.asked.clear()
    return TestClient(create_app(make_settings(), open_fake_agent))


def signed(
    subject: str, secret: str = SECRET, lasts: timedelta = SIGN_IN_LASTS, visit: str = ""
) -> dict[str, str]:
    claims = {"sub": subject, "exp": datetime.now(UTC) + lasts, "visit": visit}
    return {"Authorization": f"Bearer {jwt.encode(claims, secret, algorithm='HS256')}"}


ONE, TWO, STAFF = signed("1"), signed("2"), signed("staff")


def test_chat_returns_the_reply_sources_and_refunds(client: TestClient) -> None:
    response = client.post("/v1/chat", json={"message": " refund my eggs "}, headers=ONE)
    assert response.status_code == 200
    body = response.json()
    assert body.pop("conversation_id")
    assert body == {
        "reply": "You said refund my eggs",
        "sources": ["Refunds: Rule"],
        "refunds": [{"refund_id": 1000001, "amount": "6.40", "status": "paid"}],
        "remembered": [],
    }
    assert FakeAgent.asked == [(1, "refund my eggs", [])]


def test_chat_continues(client: TestClient) -> None:
    first = client.post("/v1/chat", json={"message": "it broke"}, headers=ONE).json()
    again = {"message": "the eggs", "conversation_id": first["conversation_id"]}
    second = client.post("/v1/chat", json=again, headers=ONE).json()

    assert second["conversation_id"] == first["conversation_id"]
    assert FakeAgent.asked[1][2] == [
        {"role": "user", "content": "it broke"},
        {"role": "assistant", "content": "You said it broke"},
    ]


def test_chat_forgets_personal_details(client: TestClient) -> None:
    first = client.post("/v1/chat", json={"message": "I am me@example.com"}, headers=ONE).json()
    again = {"message": "hi", "conversation_id": first["conversation_id"]}
    client.post("/v1/chat", json=again, headers=ONE)
    assert FakeAgent.asked[1][2][0] == {"role": "user", "content": "I am [email]"}


def test_cannot_read_another_customers_chat(client: TestClient) -> None:
    first = client.post("/v1/chat", json={"message": "secret"}, headers=ONE).json()
    again = {"message": "hi", "conversation_id": first["conversation_id"]}
    assert client.post("/v1/chat", json=again, headers=TWO).status_code == 404
    unknown = {"message": "hi", "conversation_id": "made-up"}
    assert client.post("/v1/chat", json=unknown, headers=TWO).status_code == 404
    assert len(FakeAgent.asked) == 1


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"message": "  "},
        {"message": "x" * 2001},
        {"message": "hi", "customer_id": 2},
        {"message": "a\0b"},
        [],
    ],
)
def test_bad_messages_are_refused(client: TestClient, body: object) -> None:
    assert client.post("/v1/chat", json=body, headers=ONE).status_code == 422
    assert FakeAgent.asked == []


UNSIGNED = jwt.encode({"sub": "1", "exp": 9999999999}, "", algorithm="none")
NO_EXPIRY = jwt.encode({"sub": "1", "visit": ""}, SECRET, algorithm="HS256")
# Before notes existed. It does not say if this is a demo, where strangers share customers.
OLD = jwt.encode({"sub": "1", "exp": 9999999999, "demo": True}, SECRET, algorithm="HS256")


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer nonsense"},
        {"Authorization": f"Bearer {UNSIGNED}"},
        {"Authorization": f"Bearer {NO_EXPIRY}"},
        {"Authorization": f"Bearer {OLD}"},
        signed("1", SECRET[::-1]),
        signed("1", lasts=timedelta(seconds=-1)),
    ],
)
def test_chat_needs_a_valid_sign_in(client: TestClient, headers: dict[str, str]) -> None:
    assert client.post("/v1/chat", json={"message": "hi"}, headers=headers).status_code == 401
    assert FakeAgent.asked == []


def test_customers_and_staff_cannot_swap_places(client: TestClient) -> None:
    decision = {"decision": "approve"}
    assert client.get("/v1/refunds/waiting", headers=ONE).status_code == 403
    path = "/v1/refunds/1000001/decision"
    assert client.post(path, json=decision, headers=ONE).status_code == 403
    assert client.post(path, json=decision).status_code == 401
    assert client.post("/v1/chat", json={"message": "hi"}, headers=STAFF).status_code == 403


def test_busy_ai_gives_a_clear_error(client: TestClient) -> None:
    response = client.post("/v1/chat", json={"message": "busy"}, headers=ONE)
    assert response.status_code == 503
    assert "secret" not in response.text


def stream(
    client: TestClient, message: str, headers: dict[str, str] = ONE
) -> list[tuple[str, dict[str, Any]]]:
    response = client.post("/v1/chat/stream", json={"message": message}, headers=headers)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    parts = [one.split("\n") for one in response.text.strip().split("\n\n")]
    return [
        (name.removeprefix("event: "), json.loads(data.removeprefix("data: ")))
        for name, data in parts
    ]


def test_stream_shows_progress_then_the_full_reply(client: TestClient) -> None:
    *progress, (last, reply) = stream(client, "refund my eggs")
    assert progress == [("tool", {"value": "my_orders"}), ("text", {"value": "You\nsaid"})]
    assert last == "done"
    assert reply["reply"] == "You said refund my eggs"
    assert reply["refunds"] == [{"refund_id": 1000001, "amount": "6.40", "status": "paid"}]
    # The normal way continues the same chat.
    again = {"message": "hi", "conversation_id": reply["conversation_id"]}
    assert client.post("/v1/chat", json=again, headers=ONE).status_code == 200
    assert FakeAgent.asked[1][2][0]["content"] == "refund my eggs"


@pytest.mark.parametrize(("message", "detail"), [("busy", "busy"), ("crash", "went wrong")])
def test_stream_errors_are_clear_and_safe(client: TestClient, message: str, detail: str) -> None:
    [(name, data)] = stream(client, message)
    assert name == "error"
    assert detail in data["detail"]
    assert "secret" not in str(data)


def test_stream_has_the_same_checks(client: TestClient) -> None:
    path, hello = "/v1/chat/stream", {"message": "hi"}
    assert client.post(path, json=hello).status_code == 401
    assert client.post(path, json=hello, headers=STAFF).status_code == 403
    assert client.post(path, json={"message": " "}, headers=ONE).status_code == 422
    unknown = {**hello, "conversation_id": "made-up"}
    assert client.post(path, json=unknown, headers=ONE).status_code == 404
    # Both ways share one limit. The unknown chat above counted too.
    for _ in range(MESSAGES_PER_HOUR - 1):
        assert client.post("/v1/chat", json=hello, headers=ONE).status_code == 200
    assert client.post(path, json=hello, headers=ONE).status_code == 429


def test_page_is_served_with_safe_headers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "index.html").write_text("<p>chat</p>")
    monkeypatch.setattr(api, "PAGE", tmp_path)
    client = TestClient(create_app(make_settings(), open_fake_agent))
    page = client.get("/")
    assert page.text == "<p>chat</p>"
    assert "script-src 'self'" in page.headers["Content-Security-Policy"]
    assert client.get("/../pyproject.toml").status_code == 404
    assert client.get("/docs").status_code == 200  # the API still comes first


def test_too_many_messages(client: TestClient) -> None:
    hello = {"message": "hi"}
    for _ in range(MESSAGES_PER_HOUR):
        assert client.post("/v1/chat", json=hello, headers=ONE).status_code == 200
    stopped = client.post("/v1/chat", json=hello, headers=ONE)
    assert stopped.status_code == 429
    assert 3500 < int(stopped.headers["Retry-After"]) <= 3600
    assert len(FakeAgent.asked) == MESSAGES_PER_HOUR
    # Only for that customer.
    assert client.post("/v1/chat", json=hello, headers=TWO).status_code == 200


def test_too_many_sign_ins(client: TestClient) -> None:
    def attempt(name: str, password: str) -> int:
        given = {"username": name, "password": password}
        return client.post("/v1/sign-in", data=given).status_code

    # Other names do not help.
    for number in range(SIGN_INS_PER_15_MINUTES):
        assert attempt(f"{number}@example.com", "guess") == 401
    assert attempt("staff@example.com", "guess") == 429


def test_missing_database_gives_a_clear_error(client: TestClient) -> None:
    response = client.get("/v1/health")
    assert (response.status_code, "127.0.0.1" in response.text) == (503, False)


def test_api_documents_itself(client: TestClient) -> None:
    assert client.get("/docs").status_code == 200
    paths = client.get("/openapi.json").json()["paths"]
    assert {"/v1/chat", "/v1/sign-in", "/v1/refunds/waiting"} <= set(paths)


def test_does_not_start_without_its_secret() -> None:
    with pytest.raises(RuntimeError, match="SIGN_IN_SECRET"):
        create_app(make_settings(sign_in_secret=None))


def test_no_demo_unless_it_is_switched_on(client: TestClient) -> None:
    assert Settings.model_fields["demo_sign_in"].default is False
    assert client.get("/v1/demo").json() == {"available": False}
    assert client.post("/v1/demo").status_code == 404


def test_demo_visitors_share_one_limit_for_each_address(client: TestClient) -> None:
    hello = {"message": "hi"}
    for number in range(MESSAGES_PER_HOUR):
        who = signed(str(1 + number % 2), visit=str(number))
        assert client.post("/v1/chat", json=hello, headers=who).status_code == 200
    assert client.post("/v1/chat", json=hello, headers=signed("3", visit="new")).status_code == 429
    # Real customers are not held up by the demo.
    assert client.post("/v1/chat", json=hello, headers=ONE).status_code == 200


@pytest.fixture(scope="module")
def database_url() -> Iterator[str]:
    with temporary_database(TEST_DATABASE) as url:
        command.upgrade(alembic_config(url), "head")
        yield url


@pytest.fixture
def real(database_url: str) -> Iterator[TestClient]:
    """The API with a real database, but still a made-up agent."""
    with psycopg.connect(database_url, autocommit=True) as owner:
        add_small_store(owner, datetime.now(UTC))
        owner.execute("TRUNCATE chats, recent_uses, accounts, notes")
        for email in ("a@example.com", "b@example.com"):
            save_account(owner, email, CUSTOMER_PASSWORD, "customer")
        save_account(owner, STAFF_EMAIL, STAFF_PASSWORD, "staff")
    real = Settings()
    readonly, staff, chats = (
        PostgresDsn(str(url).rsplit("/", 1)[0] + f"/{TEST_DATABASE}")
        for url in (real.database_readonly_url, real.database_staff_url, real.database_chats_url)
    )
    # The API does not get the owner's address, so this also shows that it does not need it.
    settings = make_settings(
        database_readonly_url=readonly,
        database_staff_url=staff,
        database_chats_url=chats,
        demo_sign_in=True,
    )
    with TestClient(create_app(settings, open_fake_agent)) as client:
        yield client


def sign_in(client: TestClient, name: str, password: str) -> dict[str, str] | None:
    response = client.post("/v1/sign-in", data={"username": name, "password": password})
    if response.status_code == 401:
        return None
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


@pytest.mark.integration
def test_signing_in(real: TestClient) -> None:
    assert real.get("/v1/health").json() == {"status": "ok"}
    headers = sign_in(real, "b@example.com", CUSTOMER_PASSWORD)
    FakeAgent.asked.clear()
    assert real.post("/v1/chat", json={"message": "hi"}, headers=headers).status_code == 200
    assert FakeAgent.asked[0][0] == 2


@pytest.mark.integration
@pytest.mark.parametrize(
    ("name", "password"),
    [
        ("a@example.com", "wrong"),
        ("a@example.com", STAFF_PASSWORD),
        ("staff@example.com", CUSTOMER_PASSWORD),
        ("staff", STAFF_PASSWORD),
        ("nobody@example.com", CUSTOMER_PASSWORD),
        ("' OR 1=1 --", CUSTOMER_PASSWORD),
    ],
)
def test_wrong_sign_in(real: TestClient, name: str, password: str) -> None:
    assert sign_in(real, name, password) is None


@pytest.mark.integration
@pytest.mark.parametrize(("choice", "status"), [("approve", "paid"), ("decline", "declined")])
def test_staff_decide_a_waiting_refund(
    real: TestClient, database_url: str, choice: str, status: str
) -> None:
    conninfo = make_conninfo(str(Settings().database_refunds_url), dbname=TEST_DATABASE)
    with psycopg.connect(conninfo, autocommit=True) as connection:
        claim = Claim(7, "damaged_item", {"Salmon": 4})
        Refunds(connection).request(1, claim, "All off", datetime.now(UTC))

    staff = sign_in(real, STAFF_EMAIL, STAFF_PASSWORD)
    [waiting] = real.get("/v1/refunds/waiting", headers=staff).json()
    assert (waiting["amount"], waiting["message"]) == ("50.00", "All off")

    path = f"/v1/refunds/{waiting['refund_id']}/decision"
    assert real.post(path, json={"decision": "maybe"}, headers=staff).status_code == 422
    decided = real.post(path, json={"decision": choice}, headers=staff)
    assert decided.json() == {"refund_id": waiting["refund_id"], "status": status}
    with psycopg.connect(database_url) as owner:
        saved = owner.execute("SELECT status, decided_by FROM refunds").fetchall()
    assert saved == [(status, "person")]
    assert real.get("/v1/refunds/waiting", headers=staff).json() == []
    assert real.post(path, json={"decision": "approve"}, headers=staff).status_code == 409


def test_starts_without_the_search_model(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing() -> None:
        raise OSError("not downloaded")

    monkeypatch.setattr(api, "embedding_model", missing)
    api.warm_up()


@pytest.mark.integration
def test_restart_keeps_the_sign_in_the_chat_and_the_limit(
    real: TestClient, database_url: str
) -> None:
    who = sign_in(real, "a@example.com", CUSTOMER_PASSWORD)
    FakeAgent.asked.clear()
    first = real.post("/v1/chat", json={"message": "I am me@example.com"}, headers=who).json()
    settings = make_settings(
        database_chats_url=PostgresDsn(
            str(Settings().database_chats_url).rsplit("/", 1)[0] + f"/{TEST_DATABASE}"
        )
    )
    restarted = TestClient(create_app(settings, open_fake_agent))
    again = {"message": "hi", "conversation_id": first["conversation_id"]}
    assert restarted.post("/v1/chat", json=again, headers=who).status_code == 200
    assert FakeAgent.asked[1][2][0]["content"] == "I am [email]"
    with psycopg.connect(database_url) as owner:
        assert owner.execute("SELECT count(*) FROM recent_uses").fetchone() == (3,)
        assert "me@example" not in str(owner.execute("SELECT * FROM chats").fetchall())


def test_reply_arrives_when_the_chat_cannot_be_saved(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_: object) -> None:
        raise psycopg.OperationalError("secret details")

    monkeypatch.setattr(MemoryChats, "add", fail)
    response = client.post("/v1/chat", json={"message": "refund it"}, headers=ONE)
    assert response.status_code == 200
    assert response.json()["refunds"]


def test_nothing_happens_when_the_limit_cannot_be_checked() -> None:
    FakeAgent.asked.clear()
    client = TestClient(create_app(make_settings(), open_fake_agent))
    response = client.post("/v1/chat", json={"message": "hi"}, headers=ONE)
    assert (response.status_code, FakeAgent.asked) == (503, [])


@pytest.mark.integration
def test_demo_is_a_customer_with_an_order(real: TestClient, database_url: str) -> None:
    started = real.post("/v1/demo").json()
    assert started["role"] == "customer"
    who = {"Authorization": f"Bearer {started['access_token']}"}
    FakeAgent.asked.clear()
    assert real.post("/v1/chat", json={"message": "hi"}, headers=who).status_code == 200
    assert FakeAgent.asked[0][0] == 1  # only Mei has an order
    assert real.get("/v1/refunds/waiting", headers=who).status_code == 403

    with psycopg.connect(database_url, autocommit=True) as owner:
        owner.execute("UPDATE orders SET status = 'cancelled', delivered_at = NULL")
    assert real.post("/v1/demo").status_code == 503


@pytest.mark.integration
def test_demos_count_as_sign_ins(real: TestClient) -> None:
    codes = [real.post("/v1/demo").status_code for _ in range(SIGN_INS_PER_15_MINUTES + 1)]
    assert codes == [200] * SIGN_INS_PER_15_MINUTES + [429]


def test_alive_does_not_touch_the_database(client: TestClient) -> None:
    """The settings here have no working database, so touching it would fail."""
    assert client.get("/v1/alive").json() == {"status": "ok"}
    assert client.get("/v1/health").status_code == 503


@pytest.mark.parametrize(
    ("header", "sent", "expected"),
    [
        (None, {"CF-Connecting-IP": "1.2.3.4"}, "testclient"),  # anyone can send a header
        ("CF-Connecting-IP", {"CF-Connecting-IP": "1.2.3.4"}, "1.2.3.4"),
        ("CF-Connecting-IP", {"X-Forwarded-For": "1.2.3.4"}, "testclient"),
    ],
)
def test_the_visitors_address_comes_from_the_header_we_trust(
    header: str | None, sent: dict[str, str], expected: str
) -> None:
    app = FastAPI()

    @app.get("/")
    def show(request: Request) -> str:
        return api.find_address(request, header)

    assert TestClient(app).get("/", headers=sent).json() == expected


def notes_of(client: TestClient, who: dict[str, str] | None) -> list[str]:
    return [one["text"] for one in client.get("/v1/notes", headers=who).json()]


@pytest.mark.integration
def test_customers_see_and_delete_only_their_own_notes(real: TestClient) -> None:
    one = sign_in(real, "a@example.com", CUSTOMER_PASSWORD)
    two = sign_in(real, "b@example.com", CUSTOMER_PASSWORD)
    for message in ("remember I am vegetarian", "remember I like tea"):
        reply = real.post("/v1/chat", json={"message": message}, headers=one).json()
        assert reply["remembered"] == [message]
    assert notes_of(real, one) == ["remember I am vegetarian", "remember I like tea"]
    assert notes_of(real, two) == []

    [first, _] = real.get("/v1/notes", headers=one).json()
    path = f"/v1/notes/{first['note_id']}"
    assert real.delete(path, headers=two).status_code == 404
    real.delete("/v1/notes", headers=two)
    assert len(notes_of(real, one)) == 2
    assert real.delete(path, headers=one).status_code == 204
    assert notes_of(real, one) == ["remember I like tea"]
    assert real.delete("/v1/notes", headers=one).status_code == 204
    assert notes_of(real, one) == []


@pytest.mark.integration
def test_demo_visitors_do_not_share_notes(real: TestClient, database_url: str) -> None:
    """They can get the same customer, and a real customer may have that number too."""
    first, second = (
        {"Authorization": f"Bearer {real.post('/v1/demo').json()['access_token']}"}
        for _ in range(2)
    )
    real.post("/v1/chat", json={"message": "remember I am Ana"}, headers=first)
    assert notes_of(real, first) == ["remember I am Ana"]
    assert notes_of(real, second) == []
    assert notes_of(real, sign_in(real, "a@example.com", CUSTOMER_PASSWORD)) == []
    with psycopg.connect(database_url) as owner:
        [(left,)] = owner.execute("SELECT expires_at - now() FROM notes").fetchall()
    assert left <= SIGN_IN_LASTS


def test_notes_need_a_customer(client: TestClient) -> None:
    for method in ("GET", "DELETE"):
        assert client.request(method, "/v1/notes").status_code == 401
        assert client.request(method, "/v1/notes", headers=STAFF).status_code == 403
    assert client.delete("/v1/notes/1", headers=STAFF).status_code == 403
