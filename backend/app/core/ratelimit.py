"""Sliding-window rate limiter.

In-memory, so limits are per API process. Swap for a Redis implementation with the same
interface before running more than one API task.
"""

from __future__ import annotations

import time
from collections import deque
from typing import Protocol


class RateLimiter(Protocol):
    def hit(self, key: str, limit: int, window_seconds: float) -> bool: ...
    def count(self, key: str, window_seconds: float) -> int: ...
    def reset(self, key: str | None = None) -> None: ...


class InMemoryRateLimiter:
    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = {}

    def _prune(self, key: str, window_seconds: float, now: float) -> deque[float]:
        hits = self._hits.setdefault(key, deque())
        while hits and hits[0] <= now - window_seconds:
            hits.popleft()
        return hits

    def hit(self, key: str, limit: int, window_seconds: float) -> bool:
        """Record one hit. Returns True if the key is now over its limit."""
        now = time.monotonic()
        hits = self._prune(key, window_seconds, now)
        hits.append(now)
        return len(hits) > limit

    def count(self, key: str, window_seconds: float) -> int:
        return len(self._prune(key, window_seconds, time.monotonic()))

    def reset(self, key: str | None = None) -> None:
        if key is None:
            self._hits.clear()
        else:
            self._hits.pop(key, None)
