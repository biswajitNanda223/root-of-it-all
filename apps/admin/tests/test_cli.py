"""End-to-end: the CLI against a real SQLite file, using the same libs as the API."""

import asyncio
from pathlib import Path

import pytest

from rio_adapters import models  # noqa: F401  (register mappers)
from rio_admin.cli import PASSWORD_ENV, main
from rio_core.config import Settings
from rio_db import Base, Database


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    s = Settings(
        environment="test",
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'admin.db'}",
        secret_key="t" * 32,  # type: ignore[arg-type]
    )

    async def create_schema() -> None:
        db = Database(s.database_url)
        async with db.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        await db.dispose()

    asyncio.run(create_schema())
    return s


def test_create_superuser_is_idempotent_and_listed(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv(PASSWORD_ENV, "adminpassword")

    assert main(["create-superuser", "--email", "Ops@Example.com"], settings) == 0
    assert "created superuser ops@example.com" in capsys.readouterr().out

    assert main(["create-superuser", "--email", "ops@example.com"], settings) == 0
    assert "already exists" in capsys.readouterr().out

    assert main(["list-users"], settings) == 0
    out = capsys.readouterr().out
    assert "ops@example.com\tsuperuser\tactive" in out
    assert "(1 of 1)" in out


def test_short_password_is_rejected(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv(PASSWORD_ENV, "short")
    assert main(["create-superuser", "--email", "x@example.com"], settings) == 1
    assert "at least 8" in capsys.readouterr().err
