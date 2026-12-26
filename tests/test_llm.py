"""Uses a pretend AI server on this computer, so no free quota is spent."""

import json
import logging
import sys
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from typing import Any

import pytest
from pydantic import BaseModel

from groceryassist import llm
from groceryassist.config import Settings
from groceryassist.llm import NoModelAvailableError, ask, check_models

URL = "postgresql://user:not-a-real-password@localhost:5432/test"
QUESTION = [{"role": "user", "content": "My name is Mei. Where is my order?"}]


class Colour(BaseModel):
    colour: str


class FakeOllama(BaseHTTPRequestHandler):
    """The model's name decides how it behaves."""

    requests: list[dict[str, Any]] = []

    def do_POST(self) -> None:
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path != "/api/chat":  # LiteLLM also looks up facts about the model
            self.send_error(404)
            return
        self.requests.append(request)
        model = request["model"]
        if model == "slow":
            time.sleep(1)
        status = {"busy": 429, "broken": 500, "missing": 404, "badkey": 401}.get(model, 200)
        content = {"empty": "", "json": '{"colour": "red"}'}.get(model, " Hello! ")
        message: dict[str, Any] = {"role": "assistant", "content": content}
        if model == "tools":
            call = {"function": {"name": "find_order", "arguments": {"number": 7}}}
            message = {"role": "assistant", "content": "", "tool_calls": [call]}
        reply = {
            "model": model,
            "message": message,
            "done": True,
            "prompt_eval_count": 12,
            "eval_count": 3,
        }
        body = json.dumps(reply if status == 200 else {"error": f"{model} secret-key-1"}).encode()
        if request.get("stream") and status == 200:
            pieces = [{**reply, "done": False}] if model == "tools" else []
            pieces += [
                {"model": model, "done": False, "message": {"role": "assistant", "content": part}}
                for part in (["Hel", "lo!"] if content.strip() and model != "tools" else [])
            ]
            nothing = {"role": "assistant", "content": ""}
            ending = (
                b"not json"
                if model == "halfway"
                else json.dumps({**reply, "message": nothing, "done_reason": "stop"}).encode()
            )
            body = b"".join(json.dumps(one).encode() + b"\n" for one in pieces) + ending + b"\n"
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except BrokenPipeError:
            pass  # the caller stopped waiting

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture(scope="module")
def server_url() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeOllama)
    Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


@pytest.fixture
def settings(server_url: str, monkeypatch: pytest.MonkeyPatch) -> Settings:
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    for name in ("GEMINI_API_KEY", "GROQ_API_KEY", "LLM_MODELS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DATABASE_URL", URL)
    monkeypatch.setenv("DATABASE_READONLY_URL", URL)
    monkeypatch.setenv("DATABASE_REFUNDS_URL", URL)
    monkeypatch.setenv("DATABASE_STAFF_URL", URL)
    monkeypatch.setenv("OLLAMA_URL", server_url)
    monkeypatch.setenv("LLM_TIMEOUT_SECONDS", "0.3")
    FakeOllama.requests.clear()
    return Settings()


def using(settings: Settings, *models: str) -> Settings:
    names = [model if "/" in model else f"ollama_chat/{model}" for model in models]
    return settings.model_copy(update={"llm_models": names})


def test_first_model_answers(settings: Settings) -> None:
    answer = ask(QUESTION, using(settings, "good", "spare"))

    assert (answer.text, answer.model) == ("Hello!", "ollama_chat/good")
    assert (answer.input_tokens, answer.output_tokens) == (12, 3)
    assert [request["model"] for request in FakeOllama.requests] == ["good"]
    assert FakeOllama.requests[0]["messages"][0]["content"] == QUESTION[0]["content"]
    assert FakeOllama.requests[0]["keep_alive"] == "30m"


@pytest.mark.parametrize("problem", ["busy", "broken", "missing", "badkey", "slow", "empty"])
def test_next_model_answers_after_a_problem(settings: Settings, problem: str) -> None:
    answer = ask(QUESTION, using(settings, problem, "good"))

    assert answer.model == "ollama_chat/good"
    # Each model is asked once. Repeating would waste free quota.
    assert [request["model"] for request in FakeOllama.requests] == [problem, "good"]


def test_answer_in_the_wrong_format_tries_the_next_model(
    settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    answer = ask(QUESTION, using(settings, "good", "json"), Colour)

    assert Colour.model_validate_json(answer.text).colour == "red"
    assert FakeOllama.requests[0]["format"]["properties"].keys() == {"colour"}
    # The rejected answer may repeat personal details, so it must not be logged.
    assert "Hello" not in caplog.text + str([record.__dict__ for record in caplog.records])


def test_model_can_ask_for_a_tool(settings: Settings) -> None:
    tool = {"type": "function", "function": {"name": "find_order", "parameters": {}}}
    answer = ask(QUESTION, using(settings, "tools"), tools=[tool])

    [call] = answer.tool_calls
    assert (call.name, json.loads(call.arguments)) == ("find_order", {"number": 7})
    assert call.id
    assert answer.text == ""
    assert "find_order" in str(FakeOllama.requests[0]["tools"])


def test_models_without_a_key_are_skipped(settings: Settings) -> None:
    models = using(settings, "gemini/some-model", "groq/some-model", "good")
    assert ask(QUESTION, models).model == "ollama_chat/good"


def test_all_models_failing_gives_every_reason(settings: Settings) -> None:
    with pytest.raises(NoModelAvailableError) as error:
        ask(QUESTION, using(settings, "gemini/some-model", "busy", "slow"))

    assert "gemini/some-model: no API key" in str(error.value)
    assert "ollama_chat/busy: RateLimitError" in str(error.value)
    assert "ollama_chat/slow: Timeout" in str(error.value)
    assert "secret-key-1" not in str(error.value)


def test_logs_show_the_model_but_not_the_message(
    settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger="groceryassist.llm"):
        ask(QUESTION, using(settings, "busy", "good"))

    ours = [record for record in caplog.records if record.name == "groceryassist.llm"]
    assert [record.message for record in ours] == ["model failed", "model answered"]
    assert "Mei" not in str([record.__dict__ for record in ours])


def test_api_keys_are_hidden(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "secret-key-1")
    monkeypatch.setenv("GROQ_API_KEY", "secret-key-2")
    settings = Settings()

    assert {"secret-key-1", "secret-key-2"} <= set(settings.secrets)
    assert "secret-key" not in repr(settings)


def test_check_reports_each_model_by_itself(
    settings: Settings, capsys: pytest.CaptureFixture[str]
) -> None:
    assert not check_models(using(settings, "good", "busy", "groq/some-model"))
    lines = capsys.readouterr().out.splitlines()
    assert "works" in lines[0]
    assert "failed: RateLimitError" in lines[1]
    assert "no API key" in lines[2]
    assert check_models(using(settings, "good"))


def test_command_line(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def run(models: str, *words: str) -> None:
        monkeypatch.setattr(llm, "get_settings", lambda: using(settings, models))
        monkeypatch.setattr(sys, "argv", ["llm", *words])
        llm.main()

    monkeypatch.setattr(llm, "setup_logging", lambda *_: None)
    run("good", "hello", "there")
    assert "good" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="No model could answer"):
        run("busy", "hello")
    # Other programs read this number: 0 means that every model works.
    for model, code in (("good", 0), ("busy", 1)):
        with pytest.raises(SystemExit) as stopped:
            run(model)
        assert stopped.value.code == code


@pytest.mark.parametrize(
    ("first", "expected"),
    [
        ("good", ["Hel", "lo!"]),
        ("busy", [None, "Hel", "lo!"]),
        ("empty", [None, "Hel", "lo!"]),
        ("halfway", ["Hel", "lo!", None, "Hel", "lo!"]),  # its pieces must be forgotten
    ],
)
def test_text_arrives_in_pieces(settings: Settings, first: str, expected: list[str | None]) -> None:
    pieces: list[str | None] = []
    answer = ask(QUESTION, using(settings, first, "good"), on_text=pieces.append)
    assert pieces == expected
    assert (answer.text, answer.input_tokens, answer.output_tokens) == ("Hello!", 12, 3)


def test_streamed_tool_calls(settings: Settings) -> None:
    tool = {"type": "function", "function": {"name": "find_order", "parameters": {}}}
    pieces: list[str | None] = []
    answer = ask(QUESTION, using(settings, "tools"), tools=[tool], on_text=pieces.append)
    [call] = answer.tool_calls
    assert (call.name, json.loads(call.arguments)) == ("find_order", {"number": 7})
    assert pieces == []
