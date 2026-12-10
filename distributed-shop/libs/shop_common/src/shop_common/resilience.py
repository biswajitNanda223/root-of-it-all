"""Failure-handling primitives for synchronous calls: circuit breaker + retry with backoff."""

from __future__ import annotations

import asyncio
import random
import time
from collections.abc import Awaitable, Callable
from enum import StrEnum


class BreakerState(StrEnum):
    closed = "closed"
    open = "open"
    half_open = "half_open"


class CircuitOpenError(Exception):
    def __init__(self, name: str, retry_in: float) -> None:
        self.retry_in = retry_in
        super().__init__(f"circuit '{name}' is open; retry in {retry_in:.1f}s")


class CircuitBreaker:
    """closed --(N consecutive failures)--> open --(reset_timeout)--> half_open --(1 probe ok)--> closed.

    While open, calls fail fast (no network, no thread/connection pile-up on a dead dependency).
    """

    def __init__(
        self,
        name: str,
        *,
        failure_threshold: int = 5,
        reset_timeout: float = 10.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.name = name
        self._threshold = failure_threshold
        self._reset = reset_timeout
        self._clock = clock
        self._failures = 0
        self._opened_at = 0.0
        self._probing = False
        self._state = BreakerState.closed

    @property
    def state(self) -> BreakerState:
        if self._state is BreakerState.open and self._clock() - self._opened_at >= self._reset:
            self._state = BreakerState.half_open
            self._probing = False
        return self._state

    def before_call(self) -> None:
        state = self.state
        if state is BreakerState.open:
            raise CircuitOpenError(self.name, self._reset - (self._clock() - self._opened_at))
        if state is BreakerState.half_open:
            if self._probing:  # only ONE probe at a time
                raise CircuitOpenError(self.name, 0.0)
            self._probing = True

    def record_success(self) -> None:
        self._failures = 0
        self._probing = False
        self._state = BreakerState.closed

    def record_failure(self) -> None:
        self._probing = False
        self._failures += 1
        if self._state is BreakerState.half_open or self._failures >= self._threshold:
            self._state = BreakerState.open
            self._opened_at = self._clock()

    def snapshot(self) -> dict[str, object]:
        return {"name": self.name, "state": self.state.value, "failures": self._failures}


async def retry[T](
    fn: Callable[[], Awaitable[T]],
    *,
    attempts: int = 3,
    base_delay: float = 0.1,
    retry_on: tuple[type[BaseException], ...] = (Exception,),
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> T:
    """Exponential backoff with full jitter. Only use for idempotent operations."""
    last: BaseException | None = None
    for attempt in range(attempts):
        try:
            return await fn()
        except retry_on as exc:
            last = exc
            if attempt < attempts - 1:
                await sleep(random.uniform(0, base_delay * 2**attempt))  # noqa: S311  (jitter, not crypto)
    assert last is not None
    raise last
