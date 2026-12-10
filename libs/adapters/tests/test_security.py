"""The crypto adapters behave as the domain's PasswordHasher / TokenIssuer ports require."""

import pytest

from rio_adapters import Argon2Hasher, JwtTokens
from rio_core.errors import UnauthorizedError


def test_argon2_round_trip() -> None:
    hasher = Argon2Hasher()
    hashed = hasher.hash("password123")
    assert hashed.startswith("$argon2")
    assert hasher.verify("password123", hashed)
    assert not hasher.verify("wrong", hashed)


def test_jwt_round_trip() -> None:
    tokens = JwtTokens("s" * 32, expire_minutes=5)
    assert tokens.verify(tokens.issue("42")) == "42"


@pytest.mark.parametrize(
    "token",
    [
        "not-a-jwt",
        JwtTokens("another-secret-another-secret-00", 5).issue("42"),  # wrong signature
        JwtTokens("s" * 32, -1).issue("42"),  # already expired
    ],
)
def test_jwt_rejects_bad_tokens(token: str) -> None:
    with pytest.raises(UnauthorizedError):
        JwtTokens("s" * 32, 5).verify(token)
