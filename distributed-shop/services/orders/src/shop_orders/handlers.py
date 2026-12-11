"""Saga reactions: how the order reacts to what inventory and payments report."""

from __future__ import annotations

from shop_common.events import (
    INVENTORY_REJECTED,
    INVENTORY_RESERVED,
    PAYMENT_FAILED,
    PAYMENT_SUCCEEDED,
    Event,
    InventoryRejected,
    InventoryReserved,
    PaymentFailed,
    PaymentSucceeded,
)
from shop_common.runtime import ServiceRuntime
from shop_orders.models import OrderStatus
from shop_orders.service import apply


async def _advance(
    rt: ServiceRuntime,
    event: Event,
    order_id: str,
    target: OrderStatus,
    *,
    reason: str | None = None,
    total: object | None = None,
) -> None:
    """Apply one saga step exactly once per event (the inbox drops redeliveries)."""
    async with rt.once(event) as s:
        if s is not None:
            await apply(s, event, order_id, target, reason=reason, total=total)


def register(rt: ServiceRuntime) -> None:
    @rt.on(INVENTORY_RESERVED)
    async def on_reserved(event: Event) -> None:
        p = event.payload(InventoryReserved)
        await _advance(rt, event, p.order_id, OrderStatus.reserved, total=p.total)

    @rt.on(INVENTORY_REJECTED)
    async def on_rejected(event: Event) -> None:
        p = event.payload(InventoryRejected)
        await _advance(rt, event, p.order_id, OrderStatus.cancelled, reason=p.reason)

    @rt.on(PAYMENT_SUCCEEDED)
    async def on_paid(event: Event) -> None:
        p = event.payload(PaymentSucceeded)
        await _advance(rt, event, p.order_id, OrderStatus.confirmed)

    @rt.on(PAYMENT_FAILED)
    async def on_payment_failed(event: Event) -> None:
        p = event.payload(PaymentFailed)
        await _advance(rt, event, p.order_id, OrderStatus.cancelled, reason=p.reason)
