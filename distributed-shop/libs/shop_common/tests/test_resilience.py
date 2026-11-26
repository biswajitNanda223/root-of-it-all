import pytest

from shop_common.resilience import BreakerState, CircuitBreaker, CircuitOpenError, retry


class Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def test_breaker_opens_then_half_opens_then_closes() -> None:
    clock = Clock()
    b = CircuitBreaker("dep", failure_threshold=3, reset_timeout=10, clock=clock)
    for _ in range(3):
        b.before_call()
        b.record_failure()
    assert b.state is BreakerState.open
    with pytest.raises(CircuitOpenError):
        b.before_call()  # fail fast, dependency untouched
    clock.t = 10
    assert b.state is BreakerState.half_open
    b.before_call()  # the single probe
    with pytest.raises(CircuitOpenError):
        b.before_call()  # concurrent callers are still rejected during the probe
    b.record_success()
    assert b.state is BreakerState.closed


def test_failed_probe_reopens() -> None:
    clock = Clock()
    b = CircuitBreaker("dep", failure_threshold=1, reset_timeout=5, clock=clock)
    b.before_call()
    b.record_failure()
    clock.t = 5
    b.before_call()
    b.record_failure()
    assert b.state is BreakerState.open


async def test_retry_backs_off_then_succeeds_or_raises() -> None:
    calls, sleeps = 0, []

    async def flaky() -> str:
        nonlocal calls
        calls += 1
        if calls < 3:
            raise OSError("nope")
        return "ok"

    async def fake_sleep(d: float) -> None:
        sleeps.append(d)

    assert await retry(flaky, attempts=3, base_delay=0.1, sleep=fake_sleep) == "ok"
    assert len(sleeps) == 2
    assert sleeps[0] <= 0.1
    assert sleeps[1] <= 0.2

    async def dead() -> None:
        raise OSError("always")

    with pytest.raises(OSError, match="always"):
        await retry(dead, attempts=2, sleep=fake_sleep)
