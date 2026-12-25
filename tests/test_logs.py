import io
import json
import logging
import subprocess
import sys

import pytest

from groceryassist.logs import JsonFormatter, log_step

SECRET = 'pass"word-é'  # noqa: S105 - made up for these tests


class Logs:
    """A logger that writes to memory, separate from the ones pytest changes."""

    def __init__(self) -> None:
        self.stream = io.StringIO()
        handler = logging.StreamHandler(self.stream)
        handler.setFormatter(JsonFormatter([SECRET]))
        self.logger = logging.Logger("test")
        self.logger.addHandler(handler)

    def read(self) -> list[dict[str, object]]:
        return [json.loads(line) for line in self.stream.getvalue().splitlines()]


@pytest.fixture
def logs() -> Logs:
    return Logs()


def test_a_finished_step_records_time_and_facts(logs: Logs) -> None:
    with log_step(logs.logger, "load") as details:
        details["rows"] = 5

    started, finished = logs.read()
    assert (started["event"], started["step"]) == ("step started", "load")
    assert (finished["event"], finished["level"]) == ("step finished", "INFO")
    assert finished["rows"] == 5
    assert isinstance(finished["seconds"], float)


@pytest.mark.parametrize("error", [ValueError("bad file"), SystemExit("bad file")])
def test_a_failed_step_records_the_error_and_still_stops(error: BaseException, logs: Logs) -> None:
    with pytest.raises(type(error)), log_step(logs.logger, "load") as details:
        details["rows"] = 5
        raise error

    failed = logs.read()[-1]
    assert (failed["event"], failed["level"], failed["rows"]) == ("step failed", "ERROR", 5)
    assert failed["error"] == f"{type(error).__name__}: bad file"


def test_passwords_are_hidden_everywhere(logs: Logs) -> None:
    logger = logs.logger
    logger.info("message %s", SECRET)
    logger.info("detail", extra={"details": {"nested": [{"value": SECRET}]}})
    logger.info("address postgresql://user:unknown-password@localhost/db")
    try:
        raise ValueError(SECRET)
    except ValueError:
        logger.exception("error")

    output = logs.stream.getvalue()
    entries = logs.read()  # still valid JSON
    assert len(entries) == 4
    assert entries[2]["event"] == "address postgresql://user:***@localhost/db"
    assert "word-é" not in output
    assert "unknown-password" not in output


def test_a_crash_is_logged_without_the_password() -> None:
    code = (
        "from groceryassist.logs import setup_logging; setup_logging('INFO', ['hunter2']);"
        "raise RuntimeError('cannot use ' + 'hunter' + '2')"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)

    entry = json.loads(result.stderr)
    assert result.returncode == 1
    assert (entry["event"], entry["level"]) == ("crashed", "CRITICAL")
    assert "RuntimeError: cannot use ***" in entry["traceback"]
