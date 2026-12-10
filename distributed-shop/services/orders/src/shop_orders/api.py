from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Header, Query, Request, Response, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from shop_common.app import runtime_of
from shop_common.auth import PrincipalDep
from shop_orders import service
from shop_orders.models import OrderRow, OrderStatus
from shop_orders.schemas import OrderIn, OrderOut

router = APIRouter(prefix="/orders", tags=["orders"])


@router.post(
    "",
    response_model=OrderOut,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Place an order (asynchronous saga)",
    description="Returns **202** immediately with status `pending`; inventory and payments continue the saga via "
    "events. Poll `GET /orders/{id}` or follow `/api/timeline/{id}` / `/api/stream`. "
    "Send an `Idempotency-Key` header to make retries safe (a replay returns the original order with 200).",
)
async def place(
    body: OrderIn,
    who: PrincipalDep,
    request: Request,
    response: Response,
    idempotency_key: Annotated[str | None, Header(max_length=100)] = None,
) -> OrderRow:
    rt = runtime_of(request)
    correlation_id: str = request.state.request_id
    try:
        async with rt.db.session() as s:
            order, created = await service.place_order(
                s, who, body, correlation_id=correlation_id, idempotency_key=idempotency_key
            )
    except (
        IntegrityError
    ):  # two concurrent requests with the same key: the loser reads the winner's order
        async with rt.db.session() as s:
            found = await service.lookup_after_race(s, who, idempotency_key or "")
        if found is None:
            raise
        order, created = found, False
    if not created:
        response.status_code = status.HTTP_200_OK
        response.headers["Idempotent-Replayed"] = "true"
    response.headers["Location"] = f"/orders/{order.id}"
    return order


@router.get("/{order_id}", response_model=OrderOut)
async def get_order(order_id: str, who: PrincipalDep, request: Request) -> OrderRow:
    async with runtime_of(request).db.session() as s:
        return await service.get_visible(s, who, order_id)


@router.get("", response_model=list[OrderOut], summary="My orders (admins see all)")
async def list_orders(
    who: PrincipalDep,
    request: Request,
    status_: Annotated[OrderStatus | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[OrderRow]:
    stmt = select(OrderRow).order_by(OrderRow.created_at.desc()).limit(limit)
    if not who.is_admin:
        stmt = stmt.where(OrderRow.customer_id == who.subject)
    if status_:
        stmt = stmt.where(OrderRow.status == status_.value)
    async with runtime_of(request).db.session() as s:
        return list((await s.scalars(stmt)).all())
