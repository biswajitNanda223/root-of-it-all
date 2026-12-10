"""Domain services against in-memory fakes: no database, no FastAPI, no crypto libraries.

If this file ever needs to import sqlalchemy or rio_adapters, the domain has leaked.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

import pytest

from rio_core.errors import ConflictError, ForbiddenError, NotFoundError, UnauthorizedError
from rio_domain import AuthService, Item, ItemService, User


def _now() -> datetime:
    return datetime.now(UTC)


class FakeUsers:
    def __init__(self) -> None:
        self.rows: dict[int, User] = {}

    async def get(self, user_id: int) -> User | None:
        return self.rows.get(user_id)

    async def get_by_email(self, email: str) -> User | None:
        return next((u for u in self.rows.values() if u.email == email), None)

    async def add(
        self, *, email: str, hashed_password: str, full_name: str | None, is_superuser: bool = False
    ) -> User:
        u = User(len(self.rows) + 1, email, hashed_password, full_name, True, is_superuser, _now())
        self.rows[u.id] = u
        return u

    async def list(self, *, limit: int, offset: int) -> tuple[list[User], int]:
        rows = list(self.rows.values())
        return rows[offset : offset + limit], len(rows)


class FakeItems:
    def __init__(self) -> None:
        self.rows: dict[int, Item] = {}

    async def get(self, item_id: int) -> Item | None:
        return self.rows.get(item_id)

    async def list_for_owner(
        self, owner_id: int, *, limit: int, offset: int
    ) -> tuple[list[Item], int]:
        rows = [i for i in self.rows.values() if i.owner_id == owner_id]
        return rows[offset : offset + limit], len(rows)

    async def add(self, *, owner_id: int, title: str, description: str | None) -> Item:
        i = Item(len(self.rows) + 1, owner_id, title, description, _now(), _now())
        self.rows[i.id] = i
        return i

    async def update(self, item_id: int, *, title: str | None, description: str | None) -> Item:
        old = self.rows[item_id]
        new = Item(
            old.id,
            old.owner_id,
            title if title is not None else old.title,
            description if description is not None else old.description,
            old.created_at,
            _now(),
        )
        self.rows[item_id] = new
        return new

    async def delete(self, item_id: int) -> None:
        self.rows.pop(item_id, None)


class FakeHasher:
    def hash(self, password: str) -> str:
        return f"hashed:{password}"

    def verify(self, password: str, hashed: str) -> bool:
        return hashed == f"hashed:{password}"


class FakeTokens:
    def __init__(self) -> None:
        self.claims: dict[str, Mapping[str, Any] | None] = {}

    def issue(self, subject: str, claims: Mapping[str, Any] | None = None) -> str:
        self.claims[subject] = claims
        return f"token:{subject}"

    def verify(self, token: str) -> str:
        if not token.startswith("token:"):
            raise UnauthorizedError("bad token")
        return token.removeprefix("token:")


@pytest.fixture
def users() -> FakeUsers:
    return FakeUsers()


@pytest.fixture
def tokens() -> FakeTokens:
    return FakeTokens()


@pytest.fixture
def auth(users: FakeUsers, tokens: FakeTokens) -> AuthService:
    return AuthService(users, FakeHasher(), tokens)


def _user(uid: int, *, superuser: bool = False) -> User:
    return User(uid, f"u{uid}@example.com", "h", None, True, superuser, _now())


async def test_register_login_authenticate(auth: AuthService) -> None:
    user = await auth.register(email="X@Example.com", password="password123", full_name=None)
    assert user.email == "x@example.com"
    assert user.hashed_password != "password123"
    token = await auth.login(email="x@example.com", password="password123")
    assert (await auth.authenticate(token)).id == user.id


async def test_duplicate_and_bad_password(auth: AuthService) -> None:
    await auth.register(email="a@b.co", password="password123", full_name=None)
    with pytest.raises(ConflictError):
        await auth.register(email="A@B.co", password="password123", full_name=None)
    with pytest.raises(UnauthorizedError):
        await auth.login(email="a@b.co", password="wrong")
    with pytest.raises(UnauthorizedError):
        await auth.authenticate("garbage")


async def test_login_carries_the_admin_claim(auth: AuthService, tokens: FakeTokens) -> None:
    await auth.ensure_superuser(email="root@example.com", password="adminpassword")
    await auth.register(email="u@example.com", password="password123", full_name=None)
    await auth.login(email="root@example.com", password="adminpassword")
    await auth.login(email="u@example.com", password="password123")
    assert tokens.claims == {"1": {"adm": True}, "2": {"adm": False}}


async def test_ensure_superuser_is_idempotent(auth: AuthService, users: FakeUsers) -> None:
    assert await auth.ensure_superuser(email="Admin@Example.com", password="adminpassword")
    assert not await auth.ensure_superuser(email="admin@example.com", password="other-password")
    (admin,) = users.rows.values()
    assert admin.is_superuser
    assert admin.email == "admin@example.com"
    assert admin.full_name == "Admin"


async def test_items_are_owner_scoped() -> None:
    svc = ItemService(FakeItems())
    alice, bob, root = _user(1), _user(2), _user(3, superuser=True)

    item = await svc.create(alice, title="t", description=None)
    assert (await svc.list(alice, limit=10, offset=0))[1] == 1
    assert (await svc.list(bob, limit=10, offset=0))[1] == 0

    with pytest.raises(ForbiddenError):
        await svc.get(bob, item.id)
    assert (await svc.get(root, item.id)).id == item.id  # superusers may read any item

    assert (await svc.update(alice, item.id, title="u", description=None)).title == "u"
    with pytest.raises(ForbiddenError):
        await svc.delete(bob, item.id)
    await svc.delete(alice, item.id)
    with pytest.raises(NotFoundError):
        await svc.get(alice, item.id)
