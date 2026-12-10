from collections.abc import AsyncIterator, Iterator

import pytest

from shop_common.bus import EventBus, InMemoryBus, RedisStreamBus
from shop_common.testing import redis_available, run_redis


@pytest.fixture(scope="session")
def redis_url() -> Iterator[str]:
    if not redis_available():
        pytest.skip("redis-server not installed")
    with run_redis() as url:
        yield url


@pytest.fixture(params=["memory", pytest.param("redis", marks=pytest.mark.redis)])
async def bus(request: pytest.FixtureRequest) -> AsyncIterator[EventBus]:
    """Every contract test runs against BOTH implementations."""
    if request.param == "memory":
        b: EventBus = InMemoryBus(max_deliveries=3, retry_delay_ms=30)
    else:
        url = request.getfixturevalue("redis_url")
        import uuid

        b = RedisStreamBus.from_url(
            url, stream=f"test:{uuid.uuid4().hex}", max_deliveries=3, retry_delay_ms=60, block_ms=50
        )
    yield b
    await b.close()
