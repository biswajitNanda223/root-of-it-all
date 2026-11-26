import pytest
from redis.asyncio import Redis

from shop_common.testing import redis_available, run_redis
from shop_gateway.proxy import HOP_BY_HOP, IDEMPOTENT
from shop_gateway.ratelimit import RedisLimiter
from shop_gateway.settings import GatewaySettings


def test_hop_by_hop_headers_are_never_forwarded_and_only_safe_methods_are_retried() -> None:
    assert {"connection", "transfer-encoding", "host", "content-length"} <= HOP_BY_HOP
    assert {"GET", "HEAD", "OPTIONS"} == IDEMPOTENT


def test_notifications_serves_both_timeline_and_stream_behind_one_breaker() -> None:
    ups = GatewaySettings().upstreams
    assert ups["timeline"][0] == ups["stream"][0] == "notifications"
    assert set(ups) == {"orders", "inventory", "payments", "timeline", "stream"}


@pytest.mark.redis
async def test_fixed_window_limit_is_enforced_and_fails_open_when_redis_is_down() -> None:
    if not redis_available():
        pytest.skip("redis-server not installed")
    with run_redis() as url:
        limiter = RedisLimiter(Redis.from_url(url, decode_responses=True), limit=3, window=60)
        results = [(await limiter.hit("alice"))[0] for _ in range(5)]
        assert results == [True, True, True, False, False]
        assert (await limiter.hit("bob"))[0] is True  # separate budget per user
    dead = RedisLimiter(Redis.from_url("redis://127.0.0.1:1/0", decode_responses=True), limit=1)
    assert await dead.hit("alice") == (
        True,
        0,
    )  # redis unreachable -> allow, never take the API down
