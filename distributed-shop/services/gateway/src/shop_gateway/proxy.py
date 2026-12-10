"""Reverse proxy with timeouts, a circuit breaker per upstream, safe retries for idempotent calls, and streaming."""

from __future__ import annotations

import logging

import httpx
from fastapi import Request
from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask

from shop_common.errors import UpstreamError, UpstreamUnavailableError
from shop_common.resilience import CircuitBreaker, CircuitOpenError, retry
from shop_common.web import request_id_var

log = logging.getLogger("shop.gateway.proxy")

HOP_BY_HOP = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "host",
    "content-length",
    "content-encoding",
}
IDEMPOTENT = {"GET", "HEAD", "OPTIONS"}


class Upstream:
    def __init__(
        self, name: str, base_url: str, client: httpx.AsyncClient, breaker: CircuitBreaker
    ) -> None:
        self.name, self.base_url, self.client, self.breaker = name, base_url, client, breaker


async def forward(up: Upstream, request: Request, path: str, body: bytes) -> StreamingResponse:
    headers = {k: v for k, v in request.headers.items() if k.lower() not in HOP_BY_HOP}
    headers["x-request-id"] = request_id_var.get() or headers.get("x-request-id", "")
    headers["x-forwarded-for"] = request.client.host if request.client else "unknown"

    async def send() -> httpx.Response:
        req = up.client.build_request(
            request.method, path, params=request.query_params, headers=headers, content=body or None
        )
        return await up.client.send(req, stream=True)

    try:
        up.breaker.before_call()
    except CircuitOpenError as exc:
        raise UpstreamUnavailableError(
            f"{up.name} is unavailable (circuit open); retry in {exc.retry_in:.0f}s"
        ) from exc

    try:
        if (
            request.method in IDEMPOTENT
        ):  # replaying a POST could create two orders - never retry non-idempotent calls
            resp = await retry(
                send,
                attempts=2,
                base_delay=0.05,
                retry_on=(httpx.ConnectError, httpx.ConnectTimeout),
            )
        else:
            resp = await send()
    except httpx.HTTPError as exc:
        up.breaker.record_failure()
        log.warning("upstream %s failed: %r", up.name, exc)
        raise UpstreamUnavailableError(f"{up.name} did not answer ({type(exc).__name__})") from exc

    if resp.status_code >= 500:
        up.breaker.record_failure()
    else:
        up.breaker.record_success()
    if resp.status_code == 502:
        await resp.aclose()
        raise UpstreamError(f"{up.name} is failing")

    out_headers = {k: v for k, v in resp.headers.items() if k.lower() not in HOP_BY_HOP}
    return StreamingResponse(
        resp.aiter_bytes(),
        status_code=resp.status_code,
        headers=out_headers,
        background=BackgroundTask(resp.aclose),
    )
