"""The (simulated) payment service provider. Swap `SimulatedProvider` for a real PSP adapter - nothing else changes."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol

from shop_common.errors import TransientError


@dataclass(frozen=True, slots=True)
class ChargeResult:
    ok: bool
    payment_id: str = ""
    reason: str = ""


class PaymentProvider(Protocol):
    async def charge(self, order_id: str, amount: Decimal, method: str) -> ChargeResult:
        """Returns a result for business outcomes (approved/declined); raises TransientError for outages."""
        ...


class SimulatedProvider:
    """Deterministic failure modes, selected by the payment method on the order:

    card_ok        approved
    card_declined  declined (business failure -> saga compensates immediately)
    card_flaky     provider outage on the first 2 attempts, then approved (exercises bus retries)
    card_broken    provider is down for good (exercises dead-lettering + compensation)
    """

    def __init__(self, credit_limit: Decimal = Decimal("1000"), *, flaky_failures: int = 2) -> None:
        self._limit = credit_limit
        self._flaky_failures = flaky_failures
        self._attempts: dict[str, int] = {}

    async def charge(self, order_id: str, amount: Decimal, method: str) -> ChargeResult:
        n = self._attempts[order_id] = self._attempts.get(order_id, 0) + 1
        if method == "card_broken":
            raise TransientError("psp unavailable")
        if method == "card_flaky" and n <= self._flaky_failures:
            raise TransientError(f"psp timeout (attempt {n})")
        if method == "card_declined":
            return ChargeResult(False, reason="card_declined")
        if amount > self._limit:
            return ChargeResult(False, reason="limit_exceeded")
        return ChargeResult(True, payment_id=uuid.uuid4().hex)

    def attempts(self, order_id: str) -> int:
        return self._attempts.get(order_id, 0)
