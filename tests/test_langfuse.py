"""Sends one reply to a real Langfuse and reads it back. Runs on GitHub, see monitoring.yml."""

import os
import time
import uuid
from datetime import timedelta

import httpx
import pytest

from groceryassist import monitoring
from tests.test_monitoring import SECOND, WORDS, ask_for_refund, make_settings, pretend_models

URL = os.environ.get("LANGFUSE_TEST_URL", "")


@pytest.mark.skipif(not URL, reason="needs a Langfuse to test with")
def test_langfuse_shows_the_reply(monkeypatch: pytest.MonkeyPatch) -> None:
    keys = os.environ["LANGFUSE_TEST_PUBLIC_KEY"], os.environ["LANGFUSE_TEST_SECRET_KEY"]
    settings = make_settings(
        langfuse_public_key=keys[0], langfuse_secret_key=keys[1], langfuse_url=URL
    )
    pretend_models(monkeypatch)
    chat = str(uuid.uuid4())
    assert monitoring.start(settings)
    with monitoring.conversation(chat):
        ask_for_refund(settings)
    monitoring.stop()

    # It accepts the data at once, but needs a while to show it.
    limit = time.monotonic() + timedelta(minutes=2).total_seconds()
    seen: list[dict[str, object]] = []
    while len(seen) < 10 and time.monotonic() < limit:
        time.sleep(3)
        response = httpx.get(
            f"{URL}/api/public/v2/observations",
            params={"sessionId": chat, "fields": "core,basic,io,metadata,model,usage"},
            auth=keys,
            timeout=10,
        )
        assert response.status_code == 200, response.text
        seen = response.json()["data"]
    names = sorted(str(one["name"]) for one in seen)
    assert names == sorted(
        ["reply", "check the message", "order_details", "request_refund", *["ask a model"] * 6]
    )
    assert not [word for word in WORDS if word in response.text]
    paid = [one for one in seen if SECOND in str(one) and one["name"] == "ask a model"]
    assert len(paid) == 3
    assert [round(float(str(one["totalCost"])), 6) for one in paid] == [0.0012] * 3
