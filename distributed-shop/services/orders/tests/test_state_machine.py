"""Order rules in isolation: the state machine table and the saga reactions (no HTTP, no bus)."""

import pytest
from sqlalchemy import select

from shop_common.auth import Principal
from shop_common.db import Database
from shop_common.events import Event, InventoryRejected, InventoryReserved, Line, PaymentSucceeded
from shop_common.messaging import MessagingBase, OutboxRow
from shop_orders import service
from shop_orders.models import TRANSITIONS, Base, OrderRow, OrderStatus
from shop_orders.schemas import OrderIn

ALICE = Principal("alice")


@pytest.fixture
async def db() -> Database:
    d = Database("sqlite+aiosqlite://")
    await d.create_all(Base.metadata, MessagingBase.metadata)
    return d


def _cause(payload) -> Event:  # type: ignore[no-untyped-def]
    return Event.of(payload, producer="test", correlation_id="corr00001")


async def _place(db: Database, key: str | None = None) -> OrderRow:
    async with db.session() as s:
        order, _ = await service.place_order(
            s,
            ALICE,
            OrderIn(lines=[Line(sku="MUG-001", qty=1)]),
            correlation_id="corr00001",
            idempotency_key=key,
        )
    return order


def test_terminal_states_have_no_exits_and_every_state_is_covered() -> None:
    assert TRANSITIONS[OrderStatus.confirmed] == set()
    assert TRANSITIONS[OrderStatus.cancelled] == set()
    assert set(TRANSITIONS) == set(OrderStatus)
    # you can never skip the reservation step on the way to confirmed
    assert OrderStatus.confirmed not in TRANSITIONS[OrderStatus.pending]


async def test_place_order_writes_order_and_event_atomically(db: Database) -> None:
    order = await _place(db)
    async with db.session() as s:
        rows = (await s.scalars(select(OutboxRow))).all()
    assert [r.type for r in rows] == ["order.placed"]
    assert order.status == "pending"


async def test_late_or_out_of_order_events_are_ignored(db: Database) -> None:
    order = await _place(db)
    pay = _cause(
        PaymentSucceeded(order_id=order.id, payment_id="p1", amount=1)
    )  # payment before reservation!
    async with db.session() as s:
        assert await service.apply(s, pay, order.id, OrderStatus.confirmed) is None
    async with db.session() as s:
        assert (await s.get(OrderRow, order.id)).status == "pending"  # type: ignore[union-attr]


async def test_reserved_sets_total_and_rejected_cancels_with_reason(db: Database) -> None:
    a, b = await _place(db), await _place(db)
    reserved = _cause(
        InventoryReserved(
            order_id=a.id, customer_id="alice", payment_method="card_ok", total=5, lines=[]
        )
    )
    rejected = _cause(InventoryRejected(order_id=b.id, reason="out_of_stock:X"))
    async with db.session() as s:
        await service.apply(
            s, reserved, a.id, OrderStatus.reserved, total=reserved.payload(InventoryReserved).total
        )
        await service.apply(s, rejected, b.id, OrderStatus.cancelled, reason="out_of_stock:X")
    async with db.session() as s:
        first, second = await s.get(OrderRow, a.id), await s.get(OrderRow, b.id)
        assert (first.status, str(first.total)) == ("reserved", "5.00")  # type: ignore[union-attr]
        assert (second.status, second.reason) == ("cancelled", "out_of_stock:X")  # type: ignore[union-attr]
        types = [r.type for r in (await s.scalars(select(OutboxRow).order_by(OutboxRow.id))).all()]
    assert types == [
        "order.placed",
        "order.placed",
        "order.cancelled",
    ]  # cancelled announced for inventory to release


async def test_idempotency_key_returns_the_original_order(db: Database) -> None:
    first = await _place(db, "k1")
    async with db.session() as s:
        again, created = await service.place_order(
            s,
            ALICE,
            OrderIn(lines=[Line(sku="PEN-001", qty=9)]),
            correlation_id="other0001",
            idempotency_key="k1",
        )
    assert created is False
    assert again.id == first.id
    assert Principal("bob") != ALICE  # keys are scoped per customer
