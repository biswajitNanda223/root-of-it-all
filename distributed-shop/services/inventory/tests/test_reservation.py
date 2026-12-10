"""Stock rules in isolation."""

import pytest
from sqlalchemy import select

from shop_common.db import Database
from shop_common.events import Event, Line, OrderCancelled, OrderPlaced
from shop_common.messaging import MessagingBase, OutboxRow
from shop_inventory import service
from shop_inventory.models import Base, Reservation, StockItem

SEED = [("A", "Item A", "10.00", 5), ("B", "Item B", "2.50", 1)]


@pytest.fixture
async def db() -> Database:
    d = Database("sqlite+aiosqlite://")
    await d.create_all(Base.metadata, MessagingBase.metadata)
    async with d.session() as s:
        await service.seed(s, SEED)
    return d


def placed(order_id: str, *lines: tuple[str, int]) -> Event:
    return Event.of(
        OrderPlaced(
            order_id=order_id,
            customer_id="c",
            payment_method="card_ok",
            lines=[Line(sku=k, qty=q) for k, q in lines],
        ),
        producer="orders",
        correlation_id="corr00001",
    )


async def stock(db: Database, sku: str) -> int:
    async with db.session() as s:
        return (await s.get(StockItem, sku)).stock  # type: ignore[union-attr]


async def emitted(db: Database) -> list[str]:
    async with db.session() as s:
        return [r.type for r in (await s.scalars(select(OutboxRow).order_by(OutboxRow.id))).all()]


async def test_seed_is_idempotent(db: Database) -> None:
    async with db.session() as s:
        await service.seed(s, [("Z", "Other", "1.00", 1)])
        assert (await s.get(StockItem, "Z")) is None  # already seeded: untouched


async def test_reserve_decrements_prices_and_announces(db: Database) -> None:
    async with db.session() as s:
        await service.reserve(
            s, placed("o1", ("A", 2), ("A", 1), ("B", 1))
        )  # duplicate SKU lines are merged
    assert (await stock(db, "A"), await stock(db, "B")) == (2, 0)
    assert await emitted(db) == ["inventory.reserved"]


async def test_one_short_line_undoes_the_whole_reservation(db: Database) -> None:
    async with db.session() as s:
        await service.reserve(s, placed("o1", ("A", 3), ("B", 2)))  # B has only 1
    assert await stock(db, "A") == 5  # A's decrement was rolled back by the savepoint
    assert await emitted(db) == ["inventory.rejected"]
    async with db.session() as s:
        assert await s.get(Reservation, "o1") is None


async def test_release_gives_back_exactly_what_was_taken_once(db: Database) -> None:
    async with db.session() as s:
        await service.reserve(s, placed("o1", ("A", 4)))
    cancel = Event.of(
        OrderCancelled(order_id="o1", reason="x"), producer="orders", correlation_id="corr00001"
    )
    for _ in range(2):  # a second release must not add stock again
        async with db.session() as s:
            await service.release(s, cancel)
    assert await stock(db, "A") == 5
    assert (await emitted(db)).count("inventory.released") == 1


async def test_release_of_an_order_that_never_reserved_is_a_noop(db: Database) -> None:
    async with db.session() as s:
        await service.reserve(s, placed("o9", ("B", 5)))  # rejected
    cancel = Event.of(
        OrderCancelled(order_id="o9", reason="out_of_stock"),
        producer="orders",
        correlation_id="corr00001",
    )
    async with db.session() as s:
        await service.release(s, cancel)
    assert await stock(db, "B") == 1
    assert "inventory.released" not in await emitted(db)


async def test_same_order_is_never_reserved_twice_even_with_a_new_event_id(db: Database) -> None:
    async with db.session() as s:
        await service.reserve(s, placed("o1", ("A", 1)))
    async with db.session() as s:
        await service.reserve(s, placed("o1", ("A", 1)))  # different event id, same business key
    assert await stock(db, "A") == 4
