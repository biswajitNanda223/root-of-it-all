from __future__ import annotations

from decimal import Decimal

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, update

from shop_common.app import runtime_of
from shop_common.auth import AdminDep, PrincipalDep
from shop_common.errors import NotFoundError
from shop_inventory.models import StockItem

router = APIRouter(prefix="/inventory", tags=["inventory"])


class StockOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    sku: str
    name: str
    price: Decimal
    stock: int


class Restock(BaseModel):
    qty: int = Field(ge=1, le=10_000)


@router.get("", response_model=list[StockOut], summary="Catalog with live stock")
async def list_stock(_: PrincipalDep, request: Request) -> list[StockItem]:
    async with runtime_of(request).db.session() as s:
        return list((await s.scalars(select(StockItem).order_by(StockItem.sku))).all())


@router.get("/{sku}", response_model=StockOut)
async def get_stock(sku: str, _: PrincipalDep, request: Request) -> StockItem:
    async with runtime_of(request).db.session() as s:
        item = await s.get(StockItem, sku)
    if item is None:
        raise NotFoundError("unknown sku")
    return item


@router.post("/{sku}/restock", response_model=StockOut, summary="Add stock (admin)")
async def restock(sku: str, body: Restock, _: AdminDep, request: Request) -> StockItem:
    async with runtime_of(request).db.session() as s:
        result = await s.execute(
            update(StockItem).where(StockItem.sku == sku).values(stock=StockItem.stock + body.qty)
        )
        if result.rowcount == 0:  # type: ignore[attr-defined]
            raise NotFoundError("unknown sku")
        item = await s.get(StockItem, sku)
        assert item is not None
        await s.refresh(item)
        return item
