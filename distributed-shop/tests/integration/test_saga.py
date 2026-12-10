"""Choreographed saga end to end: orders -> inventory -> payments -> orders, with every failure path."""

import asyncio
from decimal import Decimal

from shop_common.events import Event, Line, OrderPlaced

from .conftest import Cluster  # type: ignore[import-not-found]

HAPPY = ["order.placed", "inventory.reserved", "payment.succeeded", "order.confirmed"]


async def test_happy_path_confirms_and_reserves_stock(cluster: Cluster) -> None:
    r = await cluster.place([("MUG-001", 2), ("PEN-001", 1)])
    assert r.status_code == 202  # accepted: the work continues asynchronously
    assert r.json()["status"] == "pending"
    assert r.headers["location"] == f"/orders/{r.json()['id']}"

    order = await cluster.settled(r.json()["id"])
    assert order["status"] == "confirmed"
    assert Decimal(order["total"]) == Decimal("26.20")  # priced by inventory, not by the client
    assert await cluster.stock("MUG-001") == 18
    assert await cluster.stock("PEN-001") == 99

    pay = await cluster.gateway.get(f"/api/payments/{order['id']}", headers=await cluster.login())
    assert pay.json()["status"] == "succeeded"
    assert Decimal(pay.json()["amount"]) == Decimal("26.20")


async def test_timeline_is_the_causal_story_with_one_correlation_id(cluster: Cluster) -> None:
    r = await cluster.place([("MUG-001", 1)], **{"x-request-id": "trace0001abcd"})
    order = await cluster.settled(r.json()["id"])
    await cluster.quiesce()
    tl = (
        await cluster.gateway.get(f"/api/timeline/{order['id']}", headers=await cluster.login())
    ).json()
    assert [e["type"] for e in tl["events"]] == HAPPY
    assert (
        tl["correlation_id"] == "trace0001abcd"
    )  # the HTTP request id became the saga's correlation id
    assert {e["correlation_id"] for e in tl["events"]} == {"trace0001abcd"}
    ids = [e["event_id"] for e in tl["events"]]
    assert [e["causation_id"] for e in tl["events"]] == [
        None,
        *ids[:-1],
    ]  # each event caused by the previous one


async def test_out_of_stock_rejects_and_changes_nothing(cluster: Cluster) -> None:
    order = await cluster.settled((await cluster.place([("LAPTOP-9", 3)])).json()["id"])
    assert order["status"] == "cancelled"
    assert order["reason"] == "out_of_stock:LAPTOP-9"
    assert await cluster.stock("LAPTOP-9") == 2
    await cluster.quiesce()
    assert await cluster.timeline(order["id"]) == [
        "order.placed",
        "inventory.rejected",
        "order.cancelled",
    ]


async def test_partial_availability_is_all_or_nothing(cluster: Cluster) -> None:
    # MUG is available but LAPTOP is not: the mug decrement must be rolled back (savepoint)
    order = await cluster.settled(
        (await cluster.place([("MUG-001", 5), ("LAPTOP-9", 9)])).json()["id"]
    )
    assert order["status"] == "cancelled"
    assert await cluster.stock("MUG-001") == 20


async def test_unknown_sku_is_rejected(cluster: Cluster) -> None:
    order = await cluster.settled((await cluster.place([("NOPE-1", 1)])).json()["id"])
    assert order["reason"] == "unknown_sku:NOPE-1"


async def test_declined_card_compensates_by_releasing_stock(cluster: Cluster) -> None:
    order = await cluster.settled(
        (await cluster.place([("MUG-001", 4)], method="card_declined")).json()["id"]
    )
    assert order["status"] == "cancelled"
    assert order["reason"] == "card_declined"
    await cluster.quiesce()
    assert await cluster.stock("MUG-001") == 20  # reserved, then given back
    assert await cluster.timeline(order["id"]) == [
        "order.placed",
        "inventory.reserved",
        "payment.failed",
        "order.cancelled",
        "inventory.released",
    ]


async def test_credit_limit_exceeded_compensates(cluster: Cluster) -> None:
    order = await cluster.settled(
        (await cluster.place([("LAPTOP-9", 2)])).json()["id"]
    )  # 2400 > 1000
    assert order["reason"] == "limit_exceeded"
    await cluster.quiesce()
    assert await cluster.stock("LAPTOP-9") == 2


async def test_flaky_provider_is_retried_until_it_succeeds(cluster: Cluster) -> None:
    order = await cluster.settled(
        (await cluster.place([("PEN-001", 1)], method="card_flaky")).json()["id"]
    )
    assert order["status"] == "confirmed"
    assert cluster.provider.attempts(order["id"]) == 3  # 2 outages + the successful charge
    assert await cluster.bus.dead_letters() == []


async def test_dead_lettered_payment_triggers_compensation_not_a_hung_order(
    cluster: Cluster,
) -> None:
    order = await cluster.settled(
        (await cluster.place([("MUG-001", 3)], method="card_broken")).json()["id"]
    )
    assert order["status"] == "cancelled"
    assert order["reason"] == "psp_unavailable"
    await cluster.quiesce()
    assert await cluster.stock("MUG-001") == 20
    dead = await cluster.bus.dead_letters()
    assert [d.event.type for d in dead] == [
        "inventory.reserved"
    ]  # parked for operators, saga already compensated
    assert dead[0].group == "payments"


async def test_idempotency_key_makes_client_retries_safe(cluster: Cluster) -> None:
    first = await cluster.place([("MUG-001", 1)], **{"Idempotency-Key": "checkout-42"})
    again = await cluster.place([("MUG-001", 1)], **{"Idempotency-Key": "checkout-42"})
    assert first.status_code == 202
    assert again.status_code == 200
    assert again.headers["idempotent-replayed"] == "true"
    assert again.json()["id"] == first.json()["id"]
    await cluster.settled(first.json()["id"])
    await cluster.quiesce()
    assert await cluster.stock("MUG-001") == 19  # reserved once


async def test_duplicate_deliveries_have_no_second_effect(cluster: Cluster) -> None:
    order = await cluster.settled((await cluster.place([("MUG-001", 1)])).json()["id"])
    await cluster.quiesce()
    assert await cluster.stock("MUG-001") == 19

    # (1) transport duplicate: the broker redelivers an event that was already processed (same event id) -> inbox
    original = cluster.bus._log[0]
    assert original.type == "order.placed"
    await cluster.bus.publish(original)
    # (2) business duplicate: a *different* event id announcing the same order -> reservation business key
    again = Event.of(
        OrderPlaced(
            order_id=order["id"],
            customer_id="alice",
            payment_method="card_ok",
            lines=[Line(sku="MUG-001", qty=1)],
        ),
        producer="orders",
        correlation_id="replay000001",
    )
    await cluster.bus.publish(again)
    await cluster.quiesce()

    assert await cluster.stock("MUG-001") == 19  # still reserved exactly once
    assert await cluster.bus.dead_letters() == []  # and nothing blew up trying
    assert (await cluster.order(order["id"]))["status"] == "confirmed"


async def test_concurrent_orders_never_oversell(cluster: Cluster) -> None:
    # BOOK-042 has 5 copies; 9 customers race for one each
    responses = await asyncio.gather(*(cluster.place([("BOOK-042", 1)]) for _ in range(9)))
    orders = [await cluster.settled(r.json()["id"]) for r in responses]
    confirmed = [o for o in orders if o["status"] == "confirmed"]
    cancelled = [o for o in orders if o["status"] == "cancelled"]
    assert len(confirmed) == 5
    assert len(cancelled) == 4
    assert {o["reason"] for o in cancelled} == {"out_of_stock:BOOK-042"}
    assert await cluster.stock("BOOK-042") == 0
