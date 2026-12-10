"""Shared authentication primitives.

Hashing, tokens and `Principal` are framework-free and imported eagerly. The FastAPI dependencies
(`principal_dependency`, `require_service_key`) are loaded on first access, so code that only needs the
crypto - rio-adapters, the admin CLI, domain services that take a `Principal` - never imports FastAPI.
"""

from typing import TYPE_CHECKING, Any

from rio_auth.hashing import Argon2Hasher
from rio_auth.tokens import JwtTokens, Principal

if TYPE_CHECKING:
    from rio_auth.deps import principal_dependency, require_service_key

__all__ = ["Argon2Hasher", "JwtTokens", "Principal", "principal_dependency", "require_service_key"]

_LAZY = {"principal_dependency", "require_service_key"}


def __getattr__(name: str) -> Any:
    if name in _LAZY:
        # FastAPI is imported here, only when a web dependency is first asked for.
        from rio_auth import deps

        return getattr(deps, name)
    raise AttributeError(f"module 'rio_auth' has no attribute {name!r}")
