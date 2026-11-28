"""Bounded in-process failed-login limiter. No Redis.

State is per process and resets on restart. Behind the Vite proxy every browser shares one client
address, so the per-address limit is shared. Keys are capped to bound memory."""

import math
import time
from collections import OrderedDict, deque
from collections.abc import Callable

WINDOW_SECONDS = 15 * 60
MAX_FAILURES_PER_PAIR = 5
MAX_FAILURES_PER_ADDRESS = 20
MAX_KEYS = 10_000


class LoginRateLimiter:
    def __init__(
        self, clock: Callable[[], float] = time.monotonic, *, max_keys: int = MAX_KEYS,
        pair_limit: int = MAX_FAILURES_PER_PAIR, address_limit: int = MAX_FAILURES_PER_ADDRESS,
        window: int = WINDOW_SECONDS,
    ) -> None:
        self._clock = clock
        self._max_keys = max_keys
        self._pair_limit, self._address_limit, self._window = pair_limit, address_limit, window
        self._failures: OrderedDict[tuple[str, ...], deque[float]] = OrderedDict()

    def _recent(self, key: tuple[str, ...]) -> deque[float]:
        times = self._failures.get(key)
        if times is None:
            return deque()
        cutoff = self._clock() - self._window
        while times and times[0] <= cutoff:
            times.popleft()
        if not times:
            del self._failures[key]
            return deque()
        return times

    @staticmethod
    def _keys(address: str, username: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
        return ("pair", address[:64], username.strip().lower()[:64]), ("addr", address[:64])

    def retry_after(self, address: str, username: str) -> int | None:
        """Seconds until another attempt is allowed, or None if allowed now."""
        pair, addr = self._keys(address, username)
        waits = []
        for key, limit in ((pair, self._pair_limit), (addr, self._address_limit)):
            times = self._recent(key)
            if len(times) >= limit:
                waits.append(max(1, math.ceil(times[0] + self._window - self._clock())))
        return max(waits) if waits else None

    def record_failure(self, address: str, username: str) -> None:
        now = self._clock()
        for key in self._keys(address, username):
            times = self._failures.pop(key, None) or deque()
            times.append(now)
            self._failures[key] = times  # moves to the newest position
        while len(self._failures) > self._max_keys:
            self._failures.popitem(last=False)  # evict the oldest key

    def record_success(self, address: str, username: str) -> None:
        self._failures.pop(self._keys(address, username)[0], None)

    def __len__(self) -> int:
        return len(self._failures)
