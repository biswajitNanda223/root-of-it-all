"""Edge behaviour: auth, ownership, rate limiting, circuit breaking, aggregated health."""

import httpx
import pytest
from fastapi import FastAPI

from shop_common.auth import issue_token
from shop_gateway.main import create_app
from shop_gateway.ratelimit import NoLimiter
from shop_gateway.settings import GatewaySettings

from .conftest import SECRET, Cluster, FakeRedis  # type: ignore[import-not-found]


async def test_requests_need_a_valid_token(cluster: Cluster) -> None:
    assert (await cluster.gateway.get("/api/orders")).status_code == 401
    bad = await cluster.gateway.get("/api/orders", headers={"Authorization": "Bearer nope"})
    assert bad.status_code == 401
    assert bad.headers["content-type"] == "application/problem+json"
    wrong_pw = await cluster.gateway.post(
        "/auth/token", data={"username": "alice", "password": "x"}
    )
    assert wrong_pw.status_code == 401


async def test_customers_cannot_read_each_others_orders_admin_can(cluster: Cluster) -> None:
    mine = (await cluster.place([("PEN-001", 1)], user="alice")).json()["id"]
    await cluster.settled(mine)
    bob = await cluster.gateway.get(f"/api/orders/{mine}", headers=await cluster.login("bob"))
    assert bob.status_code == 403
    assert (
        await cluster.gateway.get(f"/api/timeline/{mine}", headers=await cluster.login("bob"))
    ).status_code == 403
    assert (
        await cluster.gateway.get(f"/api/orders/{mine}", headers=await cluster.login("admin"))
    ).status_code == 200
    bobs = (await cluster.gateway.get("/api/orders", headers=await cluster.login("bob"))).json()
    assert bobs == []


async def test_only_admins_restock(cluster: Cluster) -> None:
    url = "/api/inventory/MUG-001/restock"
    assert (
        await cluster.gateway.post(url, json={"qty": 5}, headers=await cluster.login("alice"))
    ).status_code == 403
    ok = await cluster.gateway.post(url, json={"qty": 5}, headers=await cluster.login("admin"))
    assert ok.json()["stock"] == 25


async def test_validation_errors_are_problem_json_with_request_id(cluster: Cluster) -> None:
    r = await cluster.gateway.post(
        "/api/orders",
        json={"lines": []},
        headers={**await cluster.login(), "x-request-id": "abcdef123456"},
    )
    assert r.status_code == 422
    assert r.headers["x-request-id"] == "abcdef123456"
    assert r.json()["request_id"] == "abcdef123456"
    assert r.json()["errors"]


async def test_unknown_resource_and_health(cluster: Cluster) -> None:
    assert (
        await cluster.gateway.get("/api/nothing", headers=await cluster.login())
    ).status_code == 404
    ready = await cluster.gateway.get("/health/ready")
    assert ready.status_code == 200
    assert ready.json()["checks"] == {
        "redis": True,
        "orders": True,
        "inventory": True,
        "payments": True,
        "notifications": True,
    }


# ------------------------------------------------------------------------------- gateway in isolation
def _gateway(transport: httpx.AsyncBaseTransport, **kw: object) -> FastAPI:
    s = GatewaySettings(
        environment="test",
        jwt_secret=SECRET,
        breaker_failure_threshold=3,
        breaker_reset_seconds=60,
        **kw,
    )  # type: ignore[arg-type]
    return create_app(s, transport=transport, limiter=NoLimiter(), redis=FakeRedis())  # type: ignore[arg-type]


@pytest.fixture
def alice() -> dict[str, str]:
    return {"Authorization": f"Bearer {issue_token(SECRET, 'alice')}"}


async def test_circuit_breaker_fails_fast_after_repeated_upstream_failures(
    alice: dict[str, str],
) -> None:
    calls = 0

    def dead(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ConnectError("connection refused", request=request)

    app = _gateway(httpx.MockTransport(dead))
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gw") as gw,
    ):
        codes = [
            (await gw.post("/api/orders", json={}, headers=alice)).status_code for _ in range(6)
        ]
        assert codes == [503] * 6
        assert (
            calls == 3
        )  # after 3 failures the breaker opened: the remaining calls never touched the network
        r = await gw.post("/api/orders", json={}, headers=alice)
        assert "circuit open" in r.json()["detail"]
        admin = {"Authorization": f"Bearer {issue_token(SECRET, 'root', 'admin')}"}
        states = {
            b["name"]: b["state"] for b in (await gw.get("/admin/breakers", headers=admin)).json()
        }
        assert states["orders"] == "open"


async def test_idempotent_gets_are_retried_but_posts_are_not(alice: dict[str, str]) -> None:
    seen: list[str] = []
    blips = 0

    def flaky(request: httpx.Request) -> httpx.Response:
        nonlocal blips
        seen.append(request.method)
        if request.method == "GET" and blips == 0:  # the first GET hits a transient connection blip
            blips += 1
            raise httpx.ConnectError("blip", request=request)
        return httpx.Response(200, json={"ok": True})

    app = _gateway(httpx.MockTransport(flaky))
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gw") as gw,
    ):
        assert (
            await gw.get("/api/orders", headers=alice)
        ).status_code == 200  # retried transparently
        assert seen == ["GET", "GET"]
        seen.clear()
        assert (await gw.post("/api/orders", json={}, headers=alice)).status_code == 200
        assert seen == ["POST"]  # exactly once


async def test_rate_limit_per_user(alice: dict[str, str]) -> None:
    class CountingLimiter:
        def __init__(self) -> None:
            self.n = 0

        async def hit(self, key: str) -> tuple[bool, int]:
            self.n += 1
            return self.n <= 2, 30

    app = create_app(
        GatewaySettings(environment="test", jwt_secret=SECRET),
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json={})),
        limiter=CountingLimiter(),
        redis=FakeRedis(),  # type: ignore[arg-type]
    )
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gw") as gw,
    ):
        codes = [(await gw.get("/api/orders", headers=alice)).status_code for _ in range(4)]
    assert codes == [200, 200, 429, 429]
