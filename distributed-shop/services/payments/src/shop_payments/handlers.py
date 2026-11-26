from __future__ import annotations

import logging
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from shop_common.events import (
    INVENTORY_RESERVED,
    Event,
    InventoryReserved,
    PaymentFailed,
    PaymentSucceeded,
)
from shop_common.messaging import enqueue
from shop_common.runtime import ServiceRuntime
from shop_payments.models import Payment
from shop_payments.provider import PaymentProvider

log = logging.getLogger(__name__)
PRODUCER = "payments"


def register(rt: ServiceRuntime, provider: PaymentProvider) -> None:
    @rt.on(INVENTORY_RESERVED)
    async def on_reserved(event: Event) -> None:
        p = event.payload(InventoryReserved)
        async with rt.once(event) as s:
            if s is None:
                return
            if await _exists(s, p.order_id):
                return  # this order was already charged (e.g. by the dead-letter path)
            # A TransientError propagates: this transaction (incl. the inbox row) rolls back and the bus
            # redelivers the event after its retry delay. After max deliveries the dead-letter hook compensates.
            result = await provider.charge(p.order_id, p.total, p.payment_method)
            pay = Payment(
                id=result.payment_id or uuid.uuid4().hex,
                order_id=p.order_id,
                customer_id=p.customer_id,
                amount=p.total,
                method=p.payment_method,
                status="succeeded" if result.ok else "failed",
                reason=None if result.ok else result.reason,
            )
            s.add(pay)
            out = (
                PaymentSucceeded(order_id=p.order_id, payment_id=pay.id, amount=p.total)
                if result.ok
                else PaymentFailed(order_id=p.order_id, reason=result.reason)
            )
            await enqueue(s, event.follow_up(out, producer=PRODUCER))

    @rt.on_dead_letter
    async def give_up(event: Event, exc: Exception) -> None:
        """Retries exhausted -> tell the saga so it can compensate (release stock, cancel the order)."""
        if event.type != INVENTORY_RESERVED:
            return
        p = event.payload(InventoryReserved)
        async with rt.db.session() as s:
            if await _exists(s, p.order_id):
                return
            s.add(
                Payment(
                    id=uuid.uuid4().hex,
                    order_id=p.order_id,
                    customer_id=p.customer_id,
                    amount=p.total,
                    method=p.payment_method,
                    status="failed",
                    reason="psp_unavailable",
                    attempts=rt.settings.bus_max_deliveries,
                )
            )
            await enqueue(
                s,
                event.follow_up(
                    PaymentFailed(order_id=p.order_id, reason="psp_unavailable"), producer=PRODUCER
                ),
            )
        log.error("order %s: payment gave up after retries (%r) - compensating", p.order_id, exc)


async def _exists(session: AsyncSession, order_id: str) -> bool:
    return await session.scalar(select(Payment.id).where(Payment.order_id == order_id)) is not None
