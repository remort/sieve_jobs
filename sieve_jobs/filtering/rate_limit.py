from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from collections.abc import Awaitable, Callable

from sieve_jobs.filtering.constants import DEFAULT_RATE_LIMIT_REQUESTS, DEFAULT_RATE_LIMIT_WINDOW_SEC

logger = logging.getLogger(__name__)


class RateLimiter:
    """Process-local sliding-window limiter.

    Same idea as the Redis + Lua limiter, but without Redis: request
    timestamps live in this process and are protected by an asyncio.Lock.
    """

    def __init__(
        self,
        limit: int = DEFAULT_RATE_LIMIT_REQUESTS,
        window_sec: float = DEFAULT_RATE_LIMIT_WINDOW_SEC,
        *,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if limit <= 0:
            raise ValueError("limit must be greater than zero")
        if window_sec <= 0:
            raise ValueError("window_sec must be greater than zero")

        self._limit = limit
        self._window_sec = window_sec
        self._monotonic = monotonic
        self._sleep = sleep
        self._timestamps: deque[float] = deque()
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        while True:
            async with self._lock:
                now = self._monotonic()
                cutoff = now - self._window_sec
                while self._timestamps and self._timestamps[0] <= cutoff:
                    self._timestamps.popleft()

                if len(self._timestamps) < self._limit:
                    self._timestamps.append(now)
                    return

                delay = self._timestamps[0] + self._window_sec - now

            if delay > 0:
                logger.info(
                    "groq rate limiter wait=%.2fs limit=%s/%ss",
                    delay,
                    self._limit,
                    self._window_sec,
                )
                await self._sleep(delay)


_global_rate_limiter = RateLimiter()


def get_global_rate_limiter() -> RateLimiter:
    return _global_rate_limiter


class NoopRateLimiter:
    async def acquire(self) -> None:
        return None
