"""Limits how often one person can do something."""

import math
import threading
import time
from collections import deque
from collections.abc import Callable


class Limiter:
    """Allows a number of uses in any period of this many seconds.

    Kept in memory: a restart forgets it, and one process must handle every request.
    """

    def __init__(
        self,
        most: int,
        seconds: float,
        clock: Callable[[], float] = time.monotonic,
        most_people: int = 10_000,
    ) -> None:
        self.most = most
        self.seconds = seconds
        self.clock = clock
        self.most_people = most_people
        self.lock = threading.Lock()
        self.uses: dict[str, deque[float]] = {}

    def wait(self, person: str) -> int:
        """Count one use and return 0, or return the seconds to wait first."""
        with self.lock:
            now = self.clock()
            if len(self.uses) >= self.most_people:
                self.forget_old(now)
            uses = self.uses.setdefault(person, deque())
            while uses and now - uses[0] >= self.seconds:
                uses.popleft()
            if len(uses) >= self.most:
                return math.ceil(uses[0] + self.seconds - now)
            uses.append(now)
            return 0

    def forget_old(self, now: float) -> None:
        self.uses = {
            person: uses
            for person, uses in self.uses.items()
            if uses and now - uses[-1] < self.seconds
        }
