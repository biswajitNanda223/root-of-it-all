"""Stock rules: all-or-nothing reservation and exact release."""

from __future__ import annotations

import logging
from decimal import Decimal

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from shop_common.events import (
    Event,
    InventoryRejected,
    InventoryReleased,
    InventoryReserved,
    Line,
    OrderCancelled,
    OrderPlaced,
    PricedLine,
)
from shop_common.messaging import enqueue
from shop_inventory.models import Reservation, StockItem

log = logging.getLogger(__name__)
PRODUCER = "inventory"


class _InsufficientError(Exception):
    def __init__(self, reason: str) -> None:
        self.reason = reason


def _merge(lines: list[Line]) -> dict[str, int]:
    merged: dict[str, int] = {}
    for ln in lines:
        merged[ln.sku] = merged.get(ln.sku, 0) + ln.qty
    return merged


async def reserve(session: AsyncSession, event: Event) -> None:
    placed = event.payload(OrderPlaced)
    if await session.get(Reservation, placed.order_id) is not None:
        # Second line of defence: the inbox drops redeliveries of the SAME event id; this drops a *different* event
        # for an order we already handled (business-key idempotency). Never reserve twice.
        log.info("order %s already has a reservation; ignoring %s", placed.order_id, event.id)
        return
    wanted = _merge(placed.lines)
    priced: list[PricedLine] = []
    try:
        async with session.begin_nested():  # savepoint: a failure half-way undoes every decrement
            for sku, qty in sorted(
                wanted.items()
            ):  # sorted -> consistent lock order across concurrent orders
                item = await session.get(StockItem, sku)
                if item is None:
                    raise _InsufficientError(f"unknown_sku:{sku}")
                # conditional UPDATE: atomic even with several inventory replicas (no read-modify-write race)
                result = await session.execute(
                    update(StockItem)
                    .where(StockItem.sku == sku, StockItem.stock >= qty)
                    .values(stock=StockItem.stock - qty)
                )
                if result.rowcount != 1:  # type: ignore[attr-defined]
                    raise _InsufficientError(f"out_of_stock:{sku}")
                priced.append(PricedLine(sku=sku, qty=qty, unit_price=item.price))
    except _InsufficientError as why:
        log.info("order %s rejected: %s", placed.order_id, why.reason)
        await enqueue(
            session,
            event.follow_up(
                InventoryRejected(order_id=placed.order_id, reason=why.reason), producer=PRODUCER
            ),
        )
        return
    total = sum((ln.unit_price * ln.qty for ln in priced), Decimal(0))
    session.add(
        Reservation(
            order_id=placed.order_id,
            status="reserved",
            lines=[ln.model_dump(mode="json") for ln in priced],
        )
    )
    await enqueue(
        session,
        event.follow_up(
            InventoryReserved(
                order_id=placed.order_id,
                customer_id=placed.customer_id,
                payment_method=placed.payment_method,
                total=total,
                lines=priced,
            ),
            producer=PRODUCER,
        ),
    )


async def release(session: AsyncSession, event: Event) -> None:
    """Compensation for `order.cancelled`: give back exactly what was reserved (no-op if nothing was)."""
    cancelled = event.payload(OrderCancelled)
    reservation = await session.get(Reservation, cancelled.order_id)
    if reservation is None or reservation.status != "reserved":
        return  # rejected before reserving, or already released
    for ln in reservation.lines:
        await session.execute(
            update(StockItem)
            .where(StockItem.sku == ln["sku"])
            .values(stock=StockItem.stock + int(ln["qty"]))
        )
    reservation.status = "released"
    await enqueue(
        session, event.follow_up(InventoryReleased(order_id=cancelled.order_id), producer=PRODUCER)
    )


async def seed(session: AsyncSession, rows: list[tuple[str, str, str, int]]) -> None:
    if await session.scalar(select(StockItem.sku).limit(1)) is None:
        session.add_all(
            StockItem(sku=sku, name=name, price=Decimal(price), stock=stock)
            for sku, name, price, stock in rows
        )
