"""Per-user rate limit, shared by every call through a door in this process.

A sliding one-minute window: a user may make `per_minute` calls in any 60 seconds.
It protects the database from a runaway client (for example an AI agent stuck in a
loop) and slows down anyone probing the rules. Limits come from policy.yaml.
"""

import threading
import time
from collections import defaultdict, deque

from backend.core.errors import ValidationError

WINDOW_SEC = 60.0


class RateLimitedError(ValidationError):
    label = "Too many requests"

    def __init__(self, message: str, retry_after: int):
        super().__init__(message)
        self.retry_after = retry_after


class RateLimiter:
    def __init__(self, per_minute: int, clock=time.monotonic):
        self.per_minute = per_minute
        self.clock = clock
        self._calls: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, key: str) -> None:
        """Count one call for key, or raise RateLimitedError if the window is full."""
        if self.per_minute <= 0:          # 0 disables the limit
            return
        now = self.clock()
        with self._lock:
            calls = self._calls[key]
            while calls and calls[0] <= now - WINDOW_SEC:
                calls.popleft()
            if len(calls) >= self.per_minute:
                retry_after = max(1, int(calls[0] + WINDOW_SEC - now) + 1)
                raise RateLimitedError(
                    f"Rate limit of {self.per_minute} calls per minute reached; try again in {retry_after}s",
                    retry_after)
            calls.append(now)
