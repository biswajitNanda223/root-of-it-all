from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Annotated, Any

from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import select

from shop_common.app import runtime_of
from shop_common.auth import PrincipalDep
from shop_common.errors import ForbiddenError, NotFoundError
from shop_notifications.broadcast import Broadcaster
from shop_notifications.handlers import entry_view
from shop_notifications.models import TimelineEntry

router = APIRouter(tags=["notifications"])


def broadcaster_of(request: Request) -> Broadcaster:
    b: Broadcaster = request.app.state.broadcaster
    return b


@router.get("/timeline/{order_id}", summary="Everything that happened to an order, in causal order")
async def timeline(order_id: str, who: PrincipalDep, request: Request) -> dict[str, Any]:
    async with runtime_of(request).db.session() as s:
        rows = (
            await s.scalars(
                select(TimelineEntry)
                .where(TimelineEntry.order_id == order_id)
                .order_by(TimelineEntry.id)
            )
        ).all()
    if not rows:
        raise NotFoundError("no events for this order (yet)")
    owner = next((r.customer_id for r in rows if r.customer_id), None)
    if owner != who.subject and not who.is_admin:
        raise ForbiddenError("not your order")
    return {
        "order_id": order_id,
        "correlation_id": rows[0].correlation_id,
        "events": [entry_view(r) for r in rows],
    }


async def _owned_orders(request: Request, customer_id: str) -> set[str]:
    """Orders this customer already has on the timeline (live ones are added as they appear)."""
    async with runtime_of(request).db.session() as s:
        rows = await s.scalars(
            select(TimelineEntry.order_id).where(TimelineEntry.customer_id == customer_id)
        )
        return set(rows.all())


def _visible(
    item: dict[str, Any], *, order_id: str | None, subject: str, admin: bool, owned: set[str]
) -> bool:
    """Whether a live timeline entry goes to this subscriber. Learns new orders into `owned`."""
    if order_id and item["order_id"] != order_id:
        return False
    if admin:
        return True
    if item.get("customer_id") == subject:  # placed/reserved entries carry the customer
        owned.add(item["order_id"])
    return item["order_id"] in owned


@router.get(
    "/stream",
    response_class=StreamingResponse,
    summary="Server-Sent Events: live timeline entries (admins see all, customers only their orders)",
)
async def stream(
    who: PrincipalDep, request: Request, order_id: Annotated[str | None, Query()] = None
) -> StreamingResponse:
    owned = set() if who.is_admin else await _owned_orders(request, who.subject)

    async def gen() -> AsyncIterator[str]:
        yield ": connected\n\n"
        async with broadcaster_of(request).subscribe() as q:
            while True:
                try:
                    item = await asyncio.wait_for(q.get(), timeout=15)
                except TimeoutError:
                    yield ": keep-alive\n\n"
                    continue
                if _visible(
                    item, order_id=order_id, subject=who.subject, admin=who.is_admin, owned=owned
                ):
                    yield f"event: {item['type']}\ndata: {json.dumps(item)}\n\n"

    return StreamingResponse(
        gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"}
    )
