"""API gateway: the only public entry point. Authenticates, rate-limits, correlates and routes."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any

import httpx
from fastapi import APIRouter, Depends, FastAPI, Form, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel
from redis.asyncio import Redis

from shop_common.auth import AdminDep, Principal, current_principal, issue_token
from shop_common.errors import NotFoundError, TooManyRequestsError, UnauthorizedError
from shop_common.resilience import CircuitBreaker
from shop_common.web import RequestContextMiddleware, configure_logging, register_error_handlers
from shop_gateway.proxy import Upstream, forward
from shop_gateway.ratelimit import Limiter, RedisLimiter
from shop_gateway.settings import GatewaySettings, get_settings

log = logging.getLogger("shop.gateway")

DESCRIPTION = """
**API gateway** - the single public entry point of the shop.

1. `POST /auth/token` (demo users `alice`/`alice-pw`, `admin`/`admin-pw`) issues a JWT.
2. `/api/{orders|inventory|payments|timeline|stream}/...` is authenticated, **rate limited** per user (Redis, shared by
   replicas), tagged with a correlation id (`X-Request-ID`) and proxied with **timeouts + a circuit breaker** per
   upstream. Non-idempotent calls are never retried.
3. `/health/ready` aggregates the health of every upstream and Redis.
"""


class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"  # noqa: S105


auth_router = APIRouter(tags=["auth"])
proxy_router = APIRouter(tags=["proxy"])
ops_router = APIRouter(tags=["ops"])


# ---------------------------------------------------------------------------------------------- auth
@auth_router.post(
    "/auth/token", response_model=Token, summary="Demo login (form: username, password)"
)
async def login(
    request: Request, username: Annotated[str, Form()], password: Annotated[str, Form()]
) -> Token:
    s: GatewaySettings = request.app.state.settings
    users = {
        "alice": (s.demo_customer_password.get_secret_value(), "customer"),
        "bob": (s.demo_customer_password.get_secret_value(), "customer"),
        "admin": (s.demo_admin_password.get_secret_value(), "admin"),
    }
    expected = users.get(username)
    if expected is None or expected[0] != password:
        raise UnauthorizedError("bad credentials")
    return Token(access_token=issue_token(s.jwt_secret.get_secret_value(), username, expected[1]))


# ---------------------------------------------------------------------------------------------- proxy
async def limited_principal(
    request: Request, who: Annotated[Principal, Depends(current_principal)]
) -> Principal:
    limiter: Limiter = request.app.state.limiter
    allowed, retry_after = await limiter.hit(who.subject)
    if not allowed:
        raise TooManyRequestsError(f"rate limit exceeded; retry in {retry_after}s")
    return who


async def proxy(
    path: str, request: Request, _: Annotated[Principal, Depends(limited_principal)]
) -> StreamingResponse:
    resource = path.split("/", 1)[0]
    upstream: Upstream | None = request.app.state.upstreams.get(resource)
    if upstream is None:
        raise NotFoundError(f"unknown resource '{resource}'")
    settings: GatewaySettings = request.app.state.settings
    body = await request.body()
    if len(body) > settings.max_body_bytes:
        raise NotFoundError("body too large")
    return await forward(upstream, request, "/" + path, body)


# One route per method, each with its own operationId. A single multi-method route makes FastAPI reuse one
# operationId for every method and emit them in set order, so the published contract changed between runs.
for _method in ("GET", "POST", "PUT", "PATCH", "DELETE"):
    proxy_router.add_api_route(
        "/api/{path:path}",
        proxy,
        methods=[_method],
        operation_id=f"proxy_{_method.lower()}",
        response_class=StreamingResponse,
        summary="Authenticated, rate-limited reverse proxy",
        description="`/api/orders/...` -> orders, `/api/inventory/...` -> inventory, "
        "`/api/payments/...` -> payments, `/api/timeline/...` and `/api/stream` -> notifications.",
    )


# ------------------------------------------------------------------------------------------------ ops
@ops_router.get("/health/live", summary="Process is up")
async def live() -> dict[str, str]:
    return {"status": "ok"}


@ops_router.get("/health/ready", summary="Aggregated health of redis and every upstream")
async def ready(request: Request) -> JSONResponse:
    redis: Redis = request.app.state.redis
    upstreams: dict[str, Upstream] = request.app.state.upstreams

    async def probe(up: Upstream) -> tuple[str, bool]:
        try:
            r = await up.client.get("/health/live", timeout=2)
            return up.name, r.status_code == 200
        except httpx.HTTPError:
            return up.name, False

    async def redis_ok() -> bool:
        try:
            return bool(await redis.ping())
        except Exception:
            return False

    unique = {u.name: u for u in upstreams.values()}.values()
    results, broker = await asyncio.gather(asyncio.gather(*(probe(u) for u in unique)), redis_ok())
    checks: dict[str, Any] = {"redis": broker, **dict(results)}
    ok = all(checks.values())
    return JSONResponse(
        {"status": "ok" if ok else "degraded", "checks": checks}, status_code=200 if ok else 503
    )


@ops_router.get("/admin/breakers", summary="Circuit breaker states (admin)")
async def breakers(_: AdminDep, request: Request) -> list[dict[str, object]]:
    seen: dict[str, dict[str, object]] = {}
    for up in request.app.state.upstreams.values():
        seen[up.breaker.name] = up.breaker.snapshot()
    return list(seen.values())


# --------------------------------------------------------------------------------------------- factory
def create_app(
    settings: GatewaySettings | None = None,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    limiter: Limiter | None = None,
    redis: Redis | None = None,
) -> FastAPI:
    """`transport` / `limiter` / `redis` are the dependency-injection seams used by tests."""
    settings = settings or get_settings()
    settings.check_production()
    configure_logging(settings.service_name, settings.log_level, json_output=settings.log_json)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        r = redis or Redis.from_url(settings.redis_url, decode_responses=True)
        app.state.redis = r
        app.state.limiter = limiter or RedisLimiter(r, settings.rate_limit_per_minute)
        clients: list[httpx.AsyncClient] = []
        breaker_by_url: dict[str, CircuitBreaker] = {}
        upstreams: dict[str, Upstream] = {}
        for resource, (service, url) in settings.upstreams.items():
            if (
                service not in breaker_by_url
            ):  # one breaker per backing service (timeline + stream share one)
                breaker_by_url[service] = CircuitBreaker(
                    service,
                    failure_threshold=settings.breaker_failure_threshold,
                    reset_timeout=settings.breaker_reset_seconds,
                )
            client = httpx.AsyncClient(
                base_url=url,
                timeout=httpx.Timeout(
                    settings.upstream_timeout_seconds,
                    read=None if resource == "stream" else settings.upstream_timeout_seconds,
                ),
                transport=transport,
            )
            clients.append(client)
            upstreams[resource] = Upstream(service, url, client, breaker_by_url[service])
        app.state.upstreams = upstreams
        log.info("gateway started; upstreams: %s", ", ".join(sorted(upstreams)))
        try:
            yield
        finally:
            for c in clients:
                await c.aclose()
            if redis is None:
                await r.aclose()

    app = FastAPI(
        title="API gateway",
        description=DESCRIPTION,
        version="0.1.0",
        lifespan=lifespan,
        openapi_tags=[{"name": "auth"}, {"name": "proxy"}, {"name": "ops"}],
    )
    app.state.settings = settings
    app.add_middleware(RequestContextMiddleware, service=settings.service_name)
    register_error_handlers(app)
    for router in (auth_router, proxy_router, ops_router):
        app.include_router(router)
    return app


def app_factory() -> FastAPI:
    return create_app()
