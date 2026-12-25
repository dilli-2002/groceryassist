"""Structured logs: one JSON object per line, with passwords hidden."""

import json
import logging
import re
import sys
import time
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from types import TracebackType

# The password in an address such as postgresql://user:password@host
URL_PASSWORD = re.compile(r'(://[^:/@\s"]*:)[^@\s"]+@')


class JsonFormatter(logging.Formatter):
    def __init__(self, secrets: Iterable[str] = ()) -> None:
        super().__init__()
        # json.dumps escapes some characters, so look for the escaped form.
        self.secrets = [json.dumps(secret, ensure_ascii=False)[1:-1] for secret in secrets]

    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "time": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "event": record.getMessage(),
            **getattr(record, "details", {}),
        }
        if record.exc_info:
            entry["traceback"] = self.formatException(record.exc_info)
        # Clean the finished line, so nothing can slip in through another field.
        line = json.dumps(entry, default=str, ensure_ascii=False)
        for secret in self.secrets:
            line = line.replace(secret, "***")
        return URL_PASSWORD.sub(r"\1***@", line)


def setup_logging(level: str = "INFO", secrets: Iterable[str] = ()) -> None:
    """Call once, when a program starts. Logs go to stderr, apart from normal output."""
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter(secrets))
    logging.basicConfig(level=level, handlers=[handler], force=True)

    def log_crash(
        kind: type[BaseException], error: BaseException, trace: TracebackType | None
    ) -> None:
        # Python would print the error as it is, which could show a password.
        logging.getLogger("groceryassist").critical("crashed", exc_info=(kind, error, trace))

    sys.excepthook = log_crash


@contextmanager
def log_step(logger: logging.Logger, step: str) -> Iterator[dict[str, object]]:
    """Log when a step starts and ends, and how long it took.

    Add facts to the dictionary it gives you, and they appear in the last line.
    """
    details: dict[str, object] = {}
    logger.info("step started", extra={"details": {"step": step}})
    started = time.perf_counter()
    try:
        yield details
    except (Exception, SystemExit) as error:
        summary = {"step": step, "seconds": round(time.perf_counter() - started, 2)}
        problem = f"{type(error).__name__}: {error}"
        logger.error("step failed", extra={"details": {**summary, **details, "error": problem}})
        raise
    summary = {"step": step, "seconds": round(time.perf_counter() - started, 2)}
    logger.info("step finished", extra={"details": {**summary, **details}})
