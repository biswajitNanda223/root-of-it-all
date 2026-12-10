"""Factories that assemble domain services from concrete adapters.

Apps stay the composition root: they read settings and pass plain values in here,
so this lib never reads configuration itself.
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from rio_adapters.repositories import SqlItemRepository, SqlUserRepository
from rio_adapters.security import Argon2Hasher, JwtTokens
from rio_domain import AuthService, ItemService


def build_auth_service(session: AsyncSession, *, secret: str, expire_minutes: int) -> AuthService:
    return AuthService(
        SqlUserRepository(session), Argon2Hasher(), JwtTokens(secret, expire_minutes)
    )


def build_item_service(session: AsyncSession) -> ItemService:
    return ItemService(SqlItemRepository(session))
