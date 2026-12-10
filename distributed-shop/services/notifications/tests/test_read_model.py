import asyncio

import pytest
from sqlalchemy import select

from shop_common.bus import InMemoryBus
from shop_common.db import Database
from shop_common.events import Event, OrderCancelled, OrderConfirmed, PaymentFailed
from shop_common.messaging import MessagingBase
from shop_common.runtime import ServiceRuntime
from shop_common.settings import ServiceSettings
from shop_notifications import handlers
from shop_notifications.broadcast import Broadcaster
from shop_notifications.models import Base, TimelineEntry


def test_summaries_are_human_readable() -> None:
    e = Event.of(
        OrderCancelled(order_id="o", reason="card_declined"),
        producer="orders",
        correlation_id="corr00001",
    )
    assert handlers.summarize(e) == "Order cancelled (card_declined)"
    failed = Event.of(
        PaymentFailed(order_id="o", reason="limit_exceeded"),
        producer="payments",
        correlation_id="corr00001",
    )
    assert "limit_exceeded" in handlers.summarize(failed)


async def test_broadcaster_fans_out_and_drops_for_slow_clients() -> None:
    b = Broadcaster(queue_size=1)
    async with b.subscribe() as fast, b.subscribe() as slow:
        b.publish({"n": 1})  # both queues take it
        assert fast.get_nowait() == {"n": 1}  # `fast` drains; `slow` never does
        b.publish(
            {"n": 2}
        )  # fast has room again; slow is full -> dropped for slow, publisher neither blocks nor raises
        b.publish({"n": 3})  # now both are full -> dropped for both
        assert fast.get_nowait() == {"n": 2}
        assert slow.get_nowait() == {"n": 1}  # slow kept only what fitted
        assert slow.empty()
        assert b.subscribers == 2
    assert b.subscribers == 0


@pytest.fixture
async def rt():  # type: ignore[no-untyped-def]
    db = Database("sqlite+aiosqlite://")
    await db.create_all(Base.metadata, MessagingBase.metadata)
    runtime = ServiceRuntime(ServiceSettings(service_name="notifications"), db, InMemoryBus())
    return runtime


async def test_handler_records_once_and_broadcasts_after_commit(rt: ServiceRuntime) -> None:
    b = Broadcaster()
    handlers.register(rt, b)
    event = Event.of(OrderConfirmed(order_id="o1"), producer="orders", correlation_id="corr00001")
    async with b.subscribe() as q:
        await rt._dispatch(event)
        await rt._dispatch(event)  # duplicate delivery
        assert q.qsize() == 1
        assert (await asyncio.wait_for(q.get(), 1))["type"] == "order.confirmed"
    async with rt.db.session() as s:
        assert len((await s.scalars(select(TimelineEntry))).all()) == 1
