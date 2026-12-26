"""Remember results for a while, so the same work is not done and paid for twice."""

import threading
import time
from collections import OrderedDict
from collections.abc import Callable


class Memory[T]:
    """Keeps the most recently used results. A restart forgets them."""

    def __init__(
        self, seconds: float, most: int = 1000, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.seconds = seconds
        self.most = most
        self.clock = clock
        self.lock = threading.Lock()
        self.results: OrderedDict[str, tuple[float, T]] = OrderedDict()

    def get(self, key: str) -> T | None:
        with self.lock:
            if key not in self.results:
                return None
            ends, result = self.results[key]
            if self.clock() >= ends:
                del self.results[key]
                return None
            self.results.move_to_end(key)
            return result

    def add(self, key: str, result: T) -> None:
        with self.lock:
            self.results[key] = (self.clock() + self.seconds, result)
            self.results.move_to_end(key)
            if len(self.results) > self.most:
                self.results.popitem(last=False)
