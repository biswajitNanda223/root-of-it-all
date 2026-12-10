from decimal import Decimal

import pytest
from sqlalchemy import select

from shop_common.bus import InMemoryBus
from shop_common.db import Database
from shop_common.events import (
    Event,
    InventoryReserved,
    Line,
    OrderPlaced,
    PricedLine,
)
from shop_common.messaging import MessagingBase, OutboxRelay, OutboxRow, claim, enqueue


def test_envelope_roundtrip_and_typed_payload() -> None:
    p = InventoryReserved(
        order_id="o1",
        customer_id="alice",
        payment_method="card_ok",
        total=Decimal("25.00"),
        lines=[PricedLine(sku="MUG", qty=2, unit_price=Decimal("12.50"))],
    )
    e = Event.of(p, producer="inventory", correlation_id="corr1234")
    again = Event.model_validate_json(e.model_dump_json())
    assert again == e
    assert again.payload(InventoryReserved).total == Decimal("25.00")
    with pytest.raises(ValueError, match=r"not order\.placed"):
        again.payload(OrderPlaced)


def test_follow_up_keeps_correlation_and_sets_causation() -> None:
    first = Event.of(
        OrderPlaced(
            order_id="o", customer_id="c", payment_method="m", lines=[Line(sku="s", qty=1)]
        ),
        producer="orders",
        correlation_id="corr1234",
    )
    nxt = first.follow_up(
        InventoryReserved(
            order_id="o", customer_id="c", payment_method="m", total=Decimal(1), lines=[]
        ),
        producer="inventory",
    )
    assert nxt.correlation_id == first.correlation_id
    assert nxt.causation_id == first.id


@pytest.fixture
async def db() -> Database:
    d = Database("sqlite+aiosqlite://")
    await d.create_all(MessagingBase.metadata)
    return d


def _event(n: int = 1) -> Event:
    return Event.of(
        OrderPlaced(
            order_id=f"o{n}", customer_id="c", payment_method="m", lines=[Line(sku="s", qty=1)]
        ),
        producer="orders",
        correlation_id="corr1234",
    )


async def test_inbox_claim_is_idempotent(db: Database) -> None:
    async with db.session() as s:
        assert await claim(s, "evt1", "svc") is True
        assert await claim(s, "evt1", "svc") is False  # duplicate delivery
        assert await claim(s, "evt1", "other-svc") is True  # different consumer, same event: fine
    async with db.session() as s:
        assert await claim(s, "evt1", "svc") is False  # persisted across transactions


async def test_outbox_only_publishes_committed_events(db: Database) -> None:
    bus = InMemoryBus()
    relay = OutboxRelay(db, bus)

    async def failing_business_tx() -> None:
        async with db.session() as s:
            await enqueue(s, _event(1))
            raise RuntimeError("business failure -> rollback -> the event must vanish")

    with pytest.raises(RuntimeError, match="business failure"):
        await failing_business_tx()
    async with db.session() as s:
        await enqueue(s, _event(2))
    assert await relay.flush_once() == 1
    assert await relay.flush_once() == 0  # marked as published
    await bus.publish(_event(3))  # direct publish is independent
    async with db.session() as s:
        rows = (await s.scalars(select(OutboxRow))).all()
    assert len(rows) == 1
    assert rows[0].published_at is not None


async def test_outbox_survives_broker_outage(db: Database) -> None:
    class DownBus(InMemoryBus):
        async def publish(self, event: Event) -> None:
            raise ConnectionError("broker down")

    async with db.session() as s:
        await enqueue(s, _event())
    with pytest.raises(ConnectionError):
        await OutboxRelay(db, DownBus()).flush_once()
    # nothing was marked published -> the next healthy attempt delivers it
    healthy = InMemoryBus()
    assert await OutboxRelay(db, healthy).flush_once() == 1


async def test_rollback_also_undoes_the_inbox_claim(tmp_path) -> None:  # type: ignore[no-untyped-def]
    """Regression: with pysqlite's default transaction handling the claim's SAVEPOINT committed early, so a failed
    handler's retry looked like a duplicate and the event was silently lost."""
    for url in (f"sqlite+aiosqlite:///{tmp_path}/t.db", "sqlite+aiosqlite://"):
        d = Database(url)
        await d.create_all(MessagingBase.metadata)

        async def failing_handler(d: Database = d) -> None:
            async with d.session() as s:
                assert await claim(s, "evt-1", "svc") is True
                raise RuntimeError("handler failed after claiming")

        with pytest.raises(RuntimeError, match="handler failed"):
            await failing_handler()
        async with d.session() as s:
            assert (
                await claim(s, "evt-1", "svc") is True
            )  # the claim was rolled back -> the retry may proceed
        await d.dispose()
