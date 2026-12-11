"""Event bus: at-least-once delivery, consumer groups, retries, dead-letter queue.

Two interchangeable implementations behind one Protocol:
  * `RedisStreamBus` - production: Redis Streams + consumer groups (XREADGROUP/XACK/XAUTOCLAIM)
  * `InMemoryBus`    - tests and single-process demos, same observable semantics

Delivery contract (identical for both, verified by one shared contract-test suite):
  * every consumer *group* gets every event (fan-out between services)
  * within a group each event goes to ONE consumer (scale-out between replicas)
  * a handler that raises is retried after `retry_delay` up to `max_deliveries` times, then the event is dead-lettered
    (and `on_dead_letter` is invoked so the service can compensate) and acknowledged
  * a consumer that crashes mid-handler leaves the event *pending*; another consumer reclaims it
Handlers therefore MUST be idempotent - see `messaging.claim` (inbox).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass, field
from typing import Any, Protocol

from redis.asyncio import Redis
from redis.exceptions import RedisError, ResponseError

from shop_common.events import Event

log = logging.getLogger(__name__)

Handler = Callable[[Event], Awaitable[None]]
DeadLetterHook = Callable[[Event, Exception], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class DeadLetter:
    group: str
    event: Event
    error: str
    deliveries: int


class EventBus(Protocol):
    async def publish(self, event: Event) -> None: ...

    async def consume(
        self,
        *,
        group: str,
        consumer: str,
        handler: Handler,
        stop: asyncio.Event,
        types: Collection[str] | None = None,
        on_dead_letter: DeadLetterHook | None = None,
    ) -> None:
        """Run until `stop` is set (or the task is cancelled)."""
        ...

    async def dead_letters(self) -> list[DeadLetter]: ...

    async def ping(self) -> bool: ...

    async def close(self) -> None: ...


# ======================================================================================== in-memory
@dataclass(slots=True)
class _Entry:
    event: Event
    deliveries: int = 0
    due: float = 0.0
    inflight: bool = False
    claimed_at: float = 0.0
    last_error: str = field(default="")


class InMemoryBus:
    def __init__(self, *, max_deliveries: int = 5, retry_delay_ms: int = 50) -> None:
        self._max = max_deliveries
        self._retry = retry_delay_ms / 1000
        self._log: list[Event] = []
        self._groups: dict[str, list[_Entry]] = {}
        self._dead: list[DeadLetter] = []

    async def publish(self, event: Event) -> None:
        self._log.append(event)
        for entries in self._groups.values():
            entries.append(_Entry(event))

    def _entries(self, group: str) -> list[_Entry]:
        if group not in self._groups:  # a new group replays history, like XGROUP CREATE ... 0
            self._groups[group] = [_Entry(e) for e in self._log]
        return self._groups[group]

    async def consume(
        self,
        *,
        group: str,
        consumer: str,
        handler: Handler,
        stop: asyncio.Event,
        types: Collection[str] | None = None,
        on_dead_letter: DeadLetterHook | None = None,
    ) -> None:
        entries = self._entries(group)
        while not stop.is_set():
            now = time.monotonic()
            entry = self._claimable(entries, now)
            if entry is None:
                await asyncio.sleep(0.005)
                continue
            if types is not None and entry.event.type not in types:
                entries.remove(entry)
                continue
            entry.inflight = True
            entry.claimed_at = now
            entry.deliveries += 1
            try:
                await handler(entry.event)
            except Exception as exc:
                await self._failed(group, entries, entry, exc, on_dead_letter=on_dead_letter)
            else:
                if entry in entries:
                    entries.remove(entry)

    def _claimable(self, entries: list[_Entry], now: float) -> _Entry | None:
        """An entry is available if idle and due, or "inflight" for longer than the visibility timeout
        (its consumer crashed or is stuck) - same as Redis XAUTOCLAIM min-idle semantics."""
        return next(
            (
                e
                for e in entries
                if (not e.inflight and e.due <= now)
                or (e.inflight and now - e.claimed_at >= self._retry)
            ),
            None,
        )

    async def _failed(
        self,
        group: str,
        entries: list[_Entry],
        entry: _Entry,
        exc: Exception,
        *,
        on_dead_letter: DeadLetterHook | None,
    ) -> None:
        """Schedule a retry, or dead-letter the entry once it has used up its deliveries."""
        entry.inflight, entry.last_error = False, repr(exc)
        if entry.deliveries < self._max:
            entry.due = time.monotonic() + self._retry
            return
        if entry in entries:
            entries.remove(entry)
        self._dead.append(DeadLetter(group, entry.event, repr(exc), entry.deliveries))
        if on_dead_letter:
            await on_dead_letter(entry.event, exc)

    async def dead_letters(self) -> list[DeadLetter]:
        return list(self._dead)

    async def pending(self, group: str) -> int:
        return len(self._groups.get(group, []))

    async def ping(self) -> bool:
        return True

    async def close(self) -> None:
        return None


# =========================================================================================== redis
@dataclass(frozen=True, slots=True)
class _Subscription:
    """What one `consume()` call is listening with: passed to every read path and to `_handle`."""

    group: str
    handler: Handler
    types: Collection[str] | None
    on_dead_letter: DeadLetterHook | None


class RedisStreamBus:
    def __init__(
        self,
        redis: Redis,
        *,
        stream: str = "shop:events",
        max_deliveries: int = 5,
        retry_delay_ms: int = 500,
        block_ms: int = 500,
        maxlen: int = 100_000,
    ) -> None:
        self._r: Any = redis  # redis-py's async stubs are too loose to type-check usefully
        self._stream = stream
        self._dlq = f"{stream}:dlq"
        self._max = max_deliveries
        self._retry_ms = retry_delay_ms
        self._block_ms = block_ms
        self._maxlen = maxlen

    @classmethod
    def from_url(cls, url: str, **kwargs: Any) -> RedisStreamBus:
        return cls(Redis.from_url(url, decode_responses=True), **kwargs)

    async def publish(self, event: Event) -> None:
        await self._r.xadd(
            self._stream,
            {"type": event.type, "data": event.model_dump_json()},
            maxlen=self._maxlen,
            approximate=True,
        )

    async def _ensure_group(self, group: str) -> None:
        try:
            await self._r.xgroup_create(self._stream, group, id="0", mkstream=True)
        except ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise

    async def consume(
        self,
        *,
        group: str,
        consumer: str,
        handler: Handler,
        stop: asyncio.Event,
        types: Collection[str] | None = None,
        on_dead_letter: DeadLetterHook | None = None,
    ) -> None:
        sub = _Subscription(group, handler, types, on_dead_letter)
        while not stop.is_set():
            try:
                await self._ensure_group(group)
                while not stop.is_set():
                    await self._reclaim_pending(sub, consumer)
                    await self._read_new(sub, consumer)
            except asyncio.CancelledError:
                raise
            except (
                RedisError,
                OSError,
            ) as exc:  # broker restart / network blip: back off and resume
                log.warning("bus connection problem (%s); retrying in 0.5s", exc)
                await asyncio.sleep(0.5)

    async def _reclaim_pending(self, sub: _Subscription, consumer: str) -> None:
        """1) retries + crash recovery: pending entries idle for >= retry delay (any consumer's)."""
        claimed = await self._r.xautoclaim(
            self._stream,
            sub.group,
            consumer,
            min_idle_time=self._retry_ms,
            start_id="0-0",
            count=1,
        )
        for msg_id, fields in claimed[1]:
            if fields is None:  # entry trimmed from the stream
                await self._r.xack(self._stream, sub.group, msg_id)
                continue
            deliveries = await self._deliveries(sub.group, msg_id)
            await self._handle(sub, msg_id, fields, deliveries=deliveries)

    async def _read_new(self, sub: _Subscription, consumer: str) -> None:
        """2) new entries.

        count=1 on purpose: a prefetched batch would sit idle while we work through it, and a sibling
        replica's XAUTOCLAIM would steal (and double-process) the not-yet-started messages.
        """
        resp = await self._r.xreadgroup(
            sub.group, consumer, {self._stream: ">"}, count=1, block=self._block_ms
        )
        for _, items in resp or []:
            for msg_id, fields in items:
                await self._handle(sub, msg_id, fields, deliveries=1)

    async def _deliveries(self, group: str, msg_id: str) -> int:
        rows = await self._r.xpending_range(self._stream, group, min=msg_id, max=msg_id, count=1)
        return int(rows[0]["times_delivered"]) if rows else 1

    async def _handle(
        self, sub: _Subscription, msg_id: str, fields: dict[str, str], *, deliveries: int
    ) -> None:
        group, handler, types, on_dead_letter = (
            sub.group,
            sub.handler,
            sub.types,
            sub.on_dead_letter,
        )
        try:
            event = Event.model_validate_json(fields["data"])
        except Exception as exc:  # poison pill: can never succeed -> dead-letter right away
            await self._dead_letter(group, msg_id, fields, repr(exc), deliveries)
            return
        if types is not None and event.type not in types:
            await self._r.xack(self._stream, group, msg_id)
            return
        try:
            await handler(event)
        except Exception as exc:
            if deliveries >= self._max:
                log.error(
                    "dead-lettering %s %s after %d deliveries: %r",
                    event.type,
                    event.id,
                    deliveries,
                    exc,
                )
                await self._dead_letter(group, msg_id, fields, repr(exc), deliveries)
                if on_dead_letter:
                    try:
                        await on_dead_letter(event, exc)
                    except Exception:
                        log.exception("dead-letter hook failed for %s", event.id)
            else:
                log.warning(
                    "handler failed for %s %s (delivery %d): %r",
                    event.type,
                    event.id,
                    deliveries,
                    exc,
                )
            return
        await self._r.xack(self._stream, group, msg_id)

    async def _dead_letter(
        self, group: str, msg_id: str, fields: dict[str, str], error: str, n: int
    ) -> None:
        await self._r.xadd(
            self._dlq, {**fields, "group": group, "error": error, "deliveries": str(n)}
        )
        await self._r.xack(self._stream, group, msg_id)

    async def dead_letters(self) -> list[DeadLetter]:
        out = []
        for _, f in await self._r.xrange(self._dlq):
            out.append(
                DeadLetter(
                    f["group"],
                    Event.model_validate_json(f["data"]),
                    f["error"],
                    int(f["deliveries"]),
                )
            )
        return out

    async def pending(self, group: str) -> int:
        try:
            info = await self._r.xpending(self._stream, group)
        except ResponseError:
            return 0
        return int(info["pending"])

    async def ping(self) -> bool:
        return bool(await self._r.ping())

    async def close(self) -> None:
        with contextlib.suppress(Exception):
            await self._r.aclose()
