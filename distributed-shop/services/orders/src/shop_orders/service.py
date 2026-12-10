"""Order use cases: command side (place) and saga reactions (apply events)."""

from __future__ import annotations

import logging
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from shop_common.auth import Principal
from shop_common.errors import ForbiddenError, NotFoundError
from shop_common.events import Event, OrderCancelled, OrderConfirmed, OrderPlaced
from shop_common.messaging import enqueue
from shop_orders.models import TRANSITIONS, OrderRow, OrderStatus
from shop_orders.schemas import OrderIn

log = logging.getLogger(__name__)
PRODUCER = "orders"


async def place_order(
    session: AsyncSession,
    who: Principal,
    body: OrderIn,
    *,
    correlation_id: str,
    idempotency_key: str | None,
) -> tuple[OrderRow, bool]:
    """Create the order and stage `order.placed` in ONE transaction. Returns (order, created)."""
    if idempotency_key:
        existing = await session.scalar(
            select(OrderRow).where(
                OrderRow.customer_id == who.subject, OrderRow.idempotency_key == idempotency_key
            )
        )
        if existing:
            return existing, False
    order = OrderRow(
        id=uuid.uuid4().hex,
        customer_id=who.subject,
        status=OrderStatus.pending.value,
        payment_method=body.payment_method,
        lines=[line.model_dump() for line in body.lines],
        idempotency_key=idempotency_key,
        correlation_id=correlation_id,
    )
    session.add(order)
    await enqueue(
        session,
        Event.of(
            OrderPlaced(
                order_id=order.id,
                customer_id=who.subject,
                payment_method=body.payment_method,
                lines=body.lines,
            ),
            producer=PRODUCER,
            correlation_id=correlation_id,
        ),
    )
    return order, True


async def get_visible(session: AsyncSession, who: Principal, order_id: str) -> OrderRow:
    order = await session.get(OrderRow, order_id)
    if order is None:
        raise NotFoundError("order not found")
    if order.customer_id != who.subject and not who.is_admin:
        raise ForbiddenError("not your order")
    return order


async def lookup_after_race(session: AsyncSession, who: Principal, key: str) -> OrderRow | None:
    return await session.scalar(
        select(OrderRow).where(OrderRow.customer_id == who.subject, OrderRow.idempotency_key == key)
    )


def can_move(order: OrderRow, target: OrderStatus) -> bool:
    return target in TRANSITIONS[OrderStatus(order.status)]


async def apply(
    session: AsyncSession,
    cause: Event,
    order_id: str,
    target: OrderStatus,
    *,
    reason: str | None = None,
    total: object | None = None,
) -> OrderRow | None:
    """Saga step: move the order along the state machine and stage the follow-up event.

    Out-of-order or late events (e.g. a payment result for an order that was already cancelled) are ignored.
    """
    order = await session.get(OrderRow, order_id)
    if order is None:
        log.warning("event %s for unknown order %s", cause.type, order_id)
        return None
    if not can_move(order, target):
        log.info(
            "order %s: ignoring %s (%s -> %s not allowed)",
            order_id,
            cause.type,
            order.status,
            target.value,
        )
        return None
    order.status = target.value
    if reason:
        order.reason = reason
    if total is not None:
        order.total = total  # type: ignore[assignment]
    if target is OrderStatus.confirmed:
        await enqueue(
            session, cause.follow_up(OrderConfirmed(order_id=order_id), producer=PRODUCER)
        )
    elif target is OrderStatus.cancelled:
        await enqueue(
            session,
            cause.follow_up(
                OrderCancelled(order_id=order_id, reason=reason or "unknown"), producer=PRODUCER
            ),
        )
    return order
