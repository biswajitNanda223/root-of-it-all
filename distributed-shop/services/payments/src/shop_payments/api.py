from __future__ import annotations

from decimal import Decimal

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select

from shop_common.app import runtime_of
from shop_common.auth import PrincipalDep
from shop_common.errors import ForbiddenError, NotFoundError
from shop_payments.models import Payment

router = APIRouter(prefix="/payments", tags=["payments"])


class PaymentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    order_id: str
    customer_id: str
    amount: Decimal
    method: str
    status: str
    reason: str | None
    attempts: int


@router.get("/{order_id}", response_model=PaymentOut, summary="Payment of an order")
async def get_payment(order_id: str, who: PrincipalDep, request: Request) -> Payment:
    async with runtime_of(request).db.session() as s:
        pay = await s.scalar(select(Payment).where(Payment.order_id == order_id))
    if pay is None:
        raise NotFoundError("no payment for this order (yet)")
    if pay.customer_id != who.subject and not who.is_admin:
        raise ForbiddenError("not your payment")
    return pay
