"""Stateless JWT auth shared by all services (HS256, shared secret)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated

import jwt
from fastapi import Depends, Request

from shop_common.errors import ForbiddenError, UnauthorizedError
from shop_common.settings import ServiceSettings


@dataclass(frozen=True, slots=True)
class Principal:
    subject: str
    role: str = "customer"

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"


def issue_token(secret: str, subject: str, role: str = "customer", ttl_minutes: int = 60) -> str:
    now = datetime.now(UTC)
    claims = {"sub": subject, "role": role, "iat": now, "exp": now + timedelta(minutes=ttl_minutes)}
    return jwt.encode(claims, secret, "HS256")


def decode_token(secret: str, token: str) -> Principal:
    try:
        data = jwt.decode(token, secret, algorithms=["HS256"])
        return Principal(subject=str(data["sub"]), role=str(data.get("role", "customer")))
    except (jwt.PyJWTError, KeyError) as exc:
        raise UnauthorizedError("invalid or expired token") from exc


def bearer(request: Request) -> str:
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise UnauthorizedError("missing bearer token")
    return token


async def current_principal(request: Request) -> Principal:
    settings: ServiceSettings = request.app.state.settings
    return decode_token(settings.jwt_secret.get_secret_value(), bearer(request))


PrincipalDep = Annotated[Principal, Depends(current_principal)]


async def require_admin(who: PrincipalDep) -> Principal:
    if not who.is_admin:
        raise ForbiddenError("admin role required")
    return who


AdminDep = Annotated[Principal, Depends(require_admin)]
