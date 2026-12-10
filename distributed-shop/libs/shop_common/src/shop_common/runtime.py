"""Per-service runtime: owns DB + bus, runs the outbox relay and the event consumer next to the HTTP server."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from collections.abc import AsyncIterator, Callable, Coroutine
from contextlib import asynccontextmanager
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from shop_common.bus import DeadLetterHook, EventBus, Handler
from shop_common.db import Database
from shop_common.events import Event
from shop_common.messaging import OutboxRelay, claim
from shop_common.settings import ServiceSettings

log = logging.getLogger(__name__)
Loop = Callable[[asyncio.Event], Coroutine[Any, Any, None]]


class ServiceRuntime:
    def __init__(self, settings: ServiceSettings, db: Database, bus: EventBus) -> None:
        self.settings, self.db, self.bus = settings, db, bus
        self.name = settings.service_name
        self.consumer_id = f"{self.name}-{uuid.uuid4().hex[:6]}"
        self._handlers: dict[str, Handler] = {}
        self._dead_letter: DeadLetterHook | None = None
        self._loops: list[Loop] = []
        self._stop = asyncio.Event()
        self._tasks: list[asyncio.Task[None]] = []

    # -------------------------------------------------------------------------- registration
    def on(self, event_type: str) -> Callable[[Handler], Handler]:
        def deco(fn: Handler) -> Handler:
            self._handlers[event_type] = fn
            return fn

        return deco

    def on_dead_letter(self, fn: DeadLetterHook) -> DeadLetterHook:
        self._dead_letter = fn
        return fn

    def background(self, loop: Loop) -> None:
        self._loops.append(loop)

    # ------------------------------------------------------------------------------ helpers
    @asynccontextmanager
    async def once(self, event: Event) -> AsyncIterator[AsyncSession | None]:
        """Idempotent unit of work for an event: yields a session, or None if this event was already processed.

        State changes and any `enqueue()`d follow-up events commit atomically with the inbox row.
        """
        async with self.db.session() as session:
            if not await claim(session, event.id, self.name):
                log.info("duplicate %s %s ignored", event.type, event.id)
                yield None
                return
            yield session

    async def _dispatch(self, event: Event) -> None:
        handler = self._handlers.get(event.type)
        if handler is not None:
            await handler(event)

    # -------------------------------------------------------------------------------- life
    async def start(self) -> None:
        relay = OutboxRelay(self.db, self.bus, poll_ms=self.settings.outbox_poll_ms)
        self._tasks.append(asyncio.create_task(relay.run(self._stop), name=f"{self.name}-outbox"))
        if self._handlers:
            self._tasks.append(
                asyncio.create_task(
                    self.bus.consume(
                        group=self.name,
                        consumer=self.consumer_id,
                        handler=self._dispatch,
                        stop=self._stop,
                        types=set(self._handlers),
                        on_dead_letter=self._dead_letter,
                    ),
                    name=f"{self.name}-consumer",
                )
            )
        for loop in self._loops:
            self._tasks.append(asyncio.create_task(loop(self._stop)))

    async def stop(self) -> None:
        self._stop.set()
        for t in self._tasks:
            t.cancel()
        for t in self._tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await t
        await self.bus.close()
        await self.db.dispose()
