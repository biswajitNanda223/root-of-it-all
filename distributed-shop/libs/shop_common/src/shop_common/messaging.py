"""Transactional outbox + inbox: the two halves of exactly-once *effects* over at-least-once delivery.

producer:  business change + `enqueue(event)` commit in ONE local transaction -> `OutboxRelay` publishes later
           (a crash between commit and publish cannot lose the event; a crash after publish may duplicate it)
consumer:  `claim(event_id)` inserts into the inbox in the same transaction as the side effects, so a duplicate
           delivery hits the unique constraint and is skipped.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime

from sqlalchemy import DateTime, String, Text, UniqueConstraint, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from shop_common.bus import EventBus
from shop_common.db import Database
from shop_common.events import Event

log = logging.getLogger(__name__)


def _now() -> datetime:
    return datetime.now(UTC)


class MessagingBase(DeclarativeBase):
    """Outbox/inbox tables, created in every service's own database."""


class OutboxRow(MessagingBase):
    __tablename__ = "outbox"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    event_id: Mapped[str] = mapped_column(String(32), unique=True)
    type: Mapped[str] = mapped_column(String(64))
    payload: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)


class InboxRow(MessagingBase):
    __tablename__ = "inbox"
    __table_args__ = (UniqueConstraint("event_id", "consumer", name="uq_inbox_event_consumer"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    event_id: Mapped[str] = mapped_column(String(32))
    consumer: Mapped[str] = mapped_column(String(64))
    processed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


async def enqueue(session: AsyncSession, event: Event) -> None:
    """Stage an event in the caller's transaction (it is only published if that transaction commits)."""
    session.add(OutboxRow(event_id=event.id, type=event.type, payload=event.model_dump_json()))


async def claim(session: AsyncSession, event_id: str, consumer: str) -> bool:
    """True the first time (event must be processed), False for a duplicate delivery."""
    try:
        async with session.begin_nested():
            session.add(InboxRow(event_id=event_id, consumer=consumer))
            await session.flush()
    except IntegrityError:
        return False
    return True


class OutboxRelay:
    def __init__(self, db: Database, bus: EventBus, *, poll_ms: int = 100, batch: int = 50) -> None:
        self._db, self._bus, self._poll, self._batch = db, bus, poll_ms / 1000, batch

    async def flush_once(self) -> int:
        async with self._db.session() as s:
            rows = (
                await s.scalars(
                    select(OutboxRow)
                    .where(OutboxRow.published_at.is_(None))
                    .order_by(OutboxRow.id)
                    .limit(self._batch)
                )
            ).all()
            for row in rows:
                await self._bus.publish(Event.model_validate_json(row.payload))
                row.published_at = _now()
            return len(rows)

    async def run(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                if await self.flush_once() == 0:
                    await asyncio.sleep(self._poll)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # broker down: rows stay unpublished and are retried
                log.warning("outbox relay failed (%r); retrying", exc)
                await asyncio.sleep(0.5)
