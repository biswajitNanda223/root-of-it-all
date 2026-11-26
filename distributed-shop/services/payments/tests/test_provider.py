from decimal import Decimal

import pytest

from shop_common.errors import TransientError
from shop_payments.provider import SimulatedProvider


async def test_ok_and_declined_are_business_outcomes_not_exceptions() -> None:
    p = SimulatedProvider(Decimal("100"))
    ok = await p.charge("o1", Decimal("10"), "card_ok")
    assert ok.ok
    assert ok.payment_id
    declined = await p.charge("o2", Decimal("10"), "card_declined")
    assert (declined.ok, declined.reason) == (False, "card_declined")
    over = await p.charge("o3", Decimal("100.01"), "card_ok")
    assert over.reason == "limit_exceeded"


async def test_flaky_raises_transiently_then_recovers_per_order() -> None:
    p = SimulatedProvider(flaky_failures=2)
    for _ in range(2):
        with pytest.raises(TransientError, match="timeout"):
            await p.charge("o1", Decimal(1), "card_flaky")
    assert (await p.charge("o1", Decimal(1), "card_flaky")).ok
    with pytest.raises(TransientError):  # another order starts its own failure budget
        await p.charge("o2", Decimal(1), "card_flaky")
    assert p.attempts("o1") == 3


async def test_broken_never_recovers() -> None:
    p = SimulatedProvider()
    for _ in range(5):
        with pytest.raises(TransientError, match="unavailable"):
            await p.charge("o1", Decimal(1), "card_broken")
