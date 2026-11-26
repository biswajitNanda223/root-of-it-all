"""In-process fan-out of new timeline entries to connected SSE clients."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from typing import Any


class Broadcaster:
    def __init__(self, queue_size: int = 100) -> None:
        self._subs: set[asyncio.Queue[dict[str, Any]]] = set()
        self._size = queue_size

    @contextlib.asynccontextmanager
    async def subscribe(self) -> AsyncIterator[asyncio.Queue[dict[str, Any]]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(self._size)
        self._subs.add(q)
        try:
            yield q
        finally:
            self._subs.discard(q)

    def publish(self, item: dict[str, Any]) -> None:
        for q in list(self._subs):
            with contextlib.suppress(
                asyncio.QueueFull
            ):  # slow client: drop rather than block the consumer
                q.put_nowait(item)

    @property
    def subscribers(self) -> int:
        return len(self._subs)
