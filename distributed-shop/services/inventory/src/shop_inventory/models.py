from __future__ import annotations

from decimal import Decimal
from typing import Any

from sqlalchemy import JSON, Integer, Numeric, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    """Inventory's own metadata (database per service)."""


class StockItem(Base):
    __tablename__ = "stock_items"

    sku: Mapped[str] = mapped_column(String(40), primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    price: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    stock: Mapped[int] = mapped_column(Integer)


class Reservation(Base):
    """What was taken for an order - the record that makes release (compensation) exact and idempotent."""

    __tablename__ = "reservations"

    order_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    status: Mapped[str] = mapped_column(String(20))  # reserved | released
    lines: Mapped[list[dict[str, Any]]] = mapped_column(JSON)


SEED: list[tuple[str, str, str, int]] = [
    ("MUG-001", "Enamel mug", "12.50", 20),
    ("PEN-001", "Fountain pen", "1.20", 100),
    ("BOOK-042", "Distributed Systems, 2nd ed.", "30.00", 5),
    ("LAPTOP-9", "Developer laptop", "1200.00", 2),
]
