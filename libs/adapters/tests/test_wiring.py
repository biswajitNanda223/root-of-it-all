"""The real adapters wired together: SQLAlchemy repositories + rio-auth Argon2/JWT on a SQLite file."""

from pathlib import Path

import pytest

from rio_adapters import Base, build_auth_service, build_item_service
from rio_auth import JwtTokens
from rio_core.errors import ConflictError
from rio_db import Database

SECRET = "s" * 32


@pytest.fixture
async def db(tmp_path: Path) -> Database:
    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'adapters.db'}")
    async with database.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    return database


async def test_auth_round_trip_issues_platform_tokens(db: Database) -> None:
    async with db.session() as session:
        auth = build_auth_service(session, secret=SECRET, expire_minutes=5)
        assert await auth.ensure_superuser(email="Root@Example.com", password="adminpassword")
        with pytest.raises(ConflictError):
            await auth.register(email="root@example.com", password="x" * 8, full_name=None)
        token = await auth.login(email="root@example.com", password="adminpassword")
        user = await auth.authenticate(token)

    # Any other service can verify the same token with rio-auth alone (no database access).
    principal = JwtTokens(SECRET).decode(token)
    assert principal.subject == str(user.id)
    assert principal.is_superuser
    await db.dispose()


async def test_items_persist_per_owner(db: Database) -> None:
    async with db.session() as session:
        auth = build_auth_service(session, secret=SECRET, expire_minutes=5)
        owner = await auth.register(email="o@example.com", password="password123", full_name=None)
        items = build_item_service(session)
        created = await items.create(owner, title="t", description="d")
        page, total = await items.list(owner, limit=10, offset=0)
    assert total == 1
    assert page[0].id == created.id
    await db.dispose()
