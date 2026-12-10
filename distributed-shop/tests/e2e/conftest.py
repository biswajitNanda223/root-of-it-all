"""Real processes, real Redis. Each test gets a fresh cluster (boots in ~1.5 s), so chaos tests cannot leak."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from shop_common.testing import redis_available
from tools.client import ShopClient
from tools.cluster import Cluster


@pytest.fixture
def cluster() -> Iterator[Cluster]:
    if not redis_available():
        pytest.skip("redis-server not installed")
    env = {
        "SHOP_BREAKER_FAILURE_THRESHOLD": "3",
        "SHOP_BREAKER_RESET_SECONDS": "2",
        "SHOP_UPSTREAM_TIMEOUT_SECONDS": "3",
    }
    with Cluster(port_base=18080, quiet=True, env=env) as c:
        yield c


@pytest.fixture
def alice(cluster: Cluster) -> Iterator[ShopClient]:
    client = ShopClient(cluster.base_url, "alice")
    yield client
    client.close()
