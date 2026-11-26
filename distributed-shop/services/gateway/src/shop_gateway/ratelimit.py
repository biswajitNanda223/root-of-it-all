"""Fixed-window rate limiter shared by all gateway replicas via Redis (INCR + EXPIRE)."""

from __future__ import annotations

import logging
import time
from typing import Protocol

from redis.asyncio import Redis
from redis.exceptions import RedisError

log = logging.getLogger("shop.gateway.ratelimit")


class Limiter(Protocol):
    async def hit(self, key: str) -> tuple[bool, int]:
        """Returns (allowed, seconds_until_window_resets)."""
        ...


class RedisLimiter:
    def __init__(self, redis: Redis, limit: int, window: int = 60) -> None:
        self._r, self._limit, self._window = redis, limit, window

    async def hit(self, key: str) -> tuple[bool, int]:
        bucket = int(time.time() // self._window)
        name = f"rl:{key}:{bucket}"
        try:
            count = await self._r.incr(name)
            if count == 1:
                await self._r.expire(name, self._window + 1)
        except (RedisError, OSError):
            # FAIL OPEN: a broker outage must not take the whole API down just because we cannot count requests.
            log.warning("rate limiter unavailable (redis down); allowing request")
            return True, 0
        retry_after = self._window - int(time.time() % self._window)
        return count <= self._limit, retry_after


class NoLimiter:
    async def hit(self, key: str) -> tuple[bool, int]:
        return True, 0
