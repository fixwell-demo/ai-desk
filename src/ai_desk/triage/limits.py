"""In-memory limits of one server process."""

import math
import time
from collections import OrderedDict, deque
from collections.abc import Callable

WINDOW_SECONDS = 60.0
MAX_KEYS = 10_000


class SlidingWindowLimiter:
    """At most `limit` hits per key in any window."""

    def __init__(
        self, limit: int, *, clock: Callable[[], float] = time.monotonic, max_keys: int = MAX_KEYS
    ) -> None:
        self.limit = limit
        self.clock = clock
        self.max_keys = max_keys
        # Ordered by latest counted hit, so idle keys are always at the front.
        self._hits: OrderedDict[str, deque[float]] = OrderedDict()

    def __len__(self) -> int:
        return len(self._hits)

    def hit(self, key: str) -> int | None:
        """Count a hit. When over the limit, count nothing and return the seconds to wait."""
        now = self.clock()
        expired = now - WINDOW_SECONDS
        while self._hits and next(iter(self._hits.values()))[-1] <= expired:
            self._hits.popitem(last=False)
        hits = self._hits.get(key)
        if hits is None:
            if len(self._hits) >= self.max_keys:
                self._hits.popitem(last=False)
            hits = self._hits[key] = deque()
        while hits and hits[0] <= expired:
            hits.popleft()
        if len(hits) >= self.limit:
            return max(1, math.ceil(hits[0] - expired))
        hits.append(now)
        self._hits.move_to_end(key)
        return None


class LiveSlots:
    """Bounds the live runs in flight. Never waits: a taken slot means "not now"."""

    def __init__(self, size: int) -> None:
        self.size = size
        self.in_flight = 0

    def try_acquire(self) -> bool:
        if self.in_flight >= self.size:
            return False
        self.in_flight += 1
        return True

    def release(self) -> None:
        self.in_flight -= 1
