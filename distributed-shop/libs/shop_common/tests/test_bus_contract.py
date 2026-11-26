"""One behavioural contract, two implementations (in-memory and real Redis Streams)."""

import asyncio
import contextlib
from collections.abc import AsyncIterator

from shop_common.bus import EventBus
from shop_common.events import Event, OrderCancelled, OrderConfirmed
from shop_common.testing import eventually


def ev(order_id: str = "o1", *, kind: str = "confirmed") -> Event:
    payload = (
        OrderConfirmed(order_id=order_id)
        if kind == "confirmed"
        else OrderCancelled(order_id=order_id, reason="x")
    )
    return Event.of(payload, producer="test", correlation_id="c" * 8)


@contextlib.asynccontextmanager
async def consuming(bus: EventBus, group: str, handler, **kw) -> AsyncIterator[None]:  # type: ignore[no-untyped-def]
    stop = asyncio.Event()
    task = asyncio.create_task(
        bus.consume(
            group=group, consumer=kw.pop("consumer", f"{group}-1"), handler=handler, stop=stop, **kw
        )
    )
    try:
        yield
    finally:
        stop.set()
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def test_delivers_in_order_and_acks(bus: EventBus) -> None:
    seen: list[str] = []

    async def handler(e: Event) -> None:
        seen.append(e.data["order_id"])

    for i in range(5):
        await bus.publish(ev(f"o{i}"))
    async with consuming(bus, "g", handler):
        await eventually(lambda: len(seen) == 5)
    assert seen == [f"o{i}" for i in range(5)]


async def test_every_group_gets_every_event(bus: EventBus) -> None:
    a: list[str] = []
    b: list[str] = []

    async def ha(e: Event) -> None:
        a.append(e.id)

    async def hb(e: Event) -> None:
        b.append(e.id)

    async with consuming(bus, "ga", ha), consuming(bus, "gb", hb):
        events = [ev(f"o{i}") for i in range(3)]
        for e in events:
            await bus.publish(e)
        await eventually(lambda: len(a) == 3 and len(b) == 3)
    assert sorted(a) == sorted(b) == sorted(e.id for e in events)


async def test_new_group_replays_history(bus: EventBus) -> None:
    await bus.publish(ev("early"))
    seen: list[str] = []

    async def handler(e: Event) -> None:
        seen.append(e.data["order_id"])

    async with consuming(bus, "late-joiner", handler):
        await eventually(lambda: seen == ["early"])


async def test_replicas_in_a_group_share_the_work(bus: EventBus) -> None:
    got: dict[str, list[str]] = {"r1": [], "r2": []}

    def make(name: str):  # type: ignore[no-untyped-def]
        async def handler(e: Event) -> None:
            await asyncio.sleep(0.01)
            got[name].append(e.id)

        return handler

    async with (
        consuming(bus, "g", make("r1"), consumer="r1"),
        consuming(bus, "g", make("r2"), consumer="r2"),
    ):
        events = [ev(f"o{i}") for i in range(12)]
        for e in events:
            await bus.publish(e)
        await eventually(lambda: len(got["r1"]) + len(got["r2"]) >= 12)
    every = got["r1"] + got["r2"]
    assert sorted(every) == sorted(e.id for e in events)  # each event exactly once across replicas


async def test_type_filter_skips_and_acks_other_events(bus: EventBus) -> None:
    seen: list[str] = []

    async def handler(e: Event) -> None:
        seen.append(e.type)

    await bus.publish(ev("a", kind="cancelled"))
    await bus.publish(ev("b", kind="confirmed"))
    async with consuming(bus, "g", handler, types={"order.confirmed"}):
        await eventually(lambda: seen == ["order.confirmed"])
        await asyncio.sleep(0.2)
    assert seen == ["order.confirmed"]


async def test_failed_handler_is_retried_until_it_succeeds(bus: EventBus) -> None:
    attempts = 0

    async def flaky(e: Event) -> None:
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise RuntimeError("transient")

    await bus.publish(ev())
    async with consuming(bus, "g", flaky):
        await eventually(lambda: attempts == 3, timeout=8)
        await asyncio.sleep(0.3)
    assert attempts == 3  # not redelivered after the successful ack
    assert await bus.dead_letters() == []


async def test_poison_message_is_dead_lettered_and_hook_runs(bus: EventBus) -> None:
    calls = 0
    hooked: list[tuple[str, str]] = []

    async def always_fails(e: Event) -> None:
        nonlocal calls
        calls += 1
        if e.data["order_id"] == "bad":
            raise ValueError("boom")

    async def hook(e: Event, exc: Exception) -> None:
        hooked.append((e.id, repr(exc)))

    bad = ev("bad")
    await bus.publish(bad)
    await bus.publish(ev("good"))
    async with consuming(bus, "g", always_fails, on_dead_letter=hook):
        await eventually(lambda: len(hooked) >= 1, timeout=10)
    dead = await bus.dead_letters()
    assert [d.event.id for d in dead] == [
        bad.id
    ]  # only the poison message; the good one was handled
    assert dead[0].deliveries == 3  # max_deliveries
    assert "boom" in dead[0].error
    assert hooked[0][0] == bad.id


async def test_crashed_consumer_work_is_taken_over_by_a_replica(bus: EventBus) -> None:
    started = asyncio.Event()
    done: list[str] = []

    async def hangs(e: Event) -> None:
        started.set()
        await asyncio.sleep(30)  # "process dies" while holding the message

    async def healthy(e: Event) -> None:
        done.append(e.id)

    event = ev()
    await bus.publish(event)
    stop = asyncio.Event()
    crashing = asyncio.create_task(bus.consume(group="g", consumer="c1", handler=hangs, stop=stop))
    await asyncio.wait_for(started.wait(), 5)
    crashing.cancel()  # kill -9 equivalent: no ack, message stays pending
    with contextlib.suppress(asyncio.CancelledError):
        await crashing
    async with consuming(bus, "g", healthy, consumer="c2"):
        await eventually(lambda: done == [event.id], timeout=8)
