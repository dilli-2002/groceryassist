"""Simple stand-ins, for tests that do not need the database."""

from collections.abc import Sequence

from groceryassist.accounts import Role
from groceryassist.config import Settings
from groceryassist.llm import Message


class MemoryChats:
    def __init__(self, _: Settings) -> None:
        self.chats: dict[tuple[str, int], list[Message]] = {}

    def history(self, chat_id: str, customer_id: int) -> list[Message] | None:
        return self.chats.get((chat_id, customer_id))

    def add(self, chat_id: str, customer_id: int, new: Sequence[Message]) -> None:
        self.chats.setdefault((chat_id, customer_id), []).extend(new)


class NoAccounts:
    def __init__(self, _: Settings) -> None:
        pass

    def check(self, _: str, __: str) -> Role | None:
        return None


class MemoryLimiter:
    def __init__(self, _: Settings, __: str, ___: str, most: int, seconds: int) -> None:
        self.most = most
        self.seconds = seconds
        self.uses: dict[str, int] = {}

    def wait(self, person: str) -> int:
        self.uses[person] = self.uses.get(person, 0) + 1
        return self.seconds if self.uses[person] > self.most else 0
