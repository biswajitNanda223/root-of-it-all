"""Operator commands.

This app is the reason rio-domain and rio-adapters are libs: it runs the exact same
use cases as the API (e.g. `AuthService.ensure_superuser`) with no HTTP layer at all.
Like every app, it is the composition root: it reads Settings and wires the libs.

    uv run rio-admin create-superuser --email ops@example.com  # asks for the password
    RIO_ADMIN_PASSWORD=... uv run rio-admin create-superuser --email ops@example.com
    uv run rio-admin list-users --limit 20
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import os
import sys
from collections.abc import Awaitable, Callable, Sequence
from functools import partial

from rio_adapters import SqlUserRepository, build_auth_service
from rio_core.config import Settings, get_settings
from rio_core.errors import AppError
from rio_db import Database

PASSWORD_ENV = "RIO_ADMIN_PASSWORD"  # noqa: S105  (env var name, not a secret)
MIN_PASSWORD_LENGTH = 8


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="rio-admin", description="rio operator commands")
    sub = parser.add_subparsers(dest="command", required=True)

    create = sub.add_parser("create-superuser", help="create a superuser if the email is free")
    create.add_argument("--email", required=True)
    create.add_argument("--full-name", default="Admin")

    users = sub.add_parser("list-users", help="list users, oldest first")
    users.add_argument("--limit", type=int, default=50)
    users.add_argument("--offset", type=int, default=0)
    return parser


def _read_password() -> str:
    """Never take passwords as CLI args: they end up in shell history and `ps`."""
    return os.environ.get(PASSWORD_ENV) or getpass.getpass("Password: ")


async def _create_superuser(
    db: Database, *, settings: Settings, email: str, password: str, full_name: str
) -> str:
    async with db.session() as session:
        auth = build_auth_service(
            session,
            secret=settings.secret_key.get_secret_value(),
            expire_minutes=settings.access_token_expire_minutes,
        )
        created = await auth.ensure_superuser(email=email, password=password, full_name=full_name)
    email = email.lower()
    return f"created superuser {email}" if created else f"{email} already exists; nothing changed"


async def _list_users(db: Database, *, limit: int, offset: int) -> str:
    async with db.session() as session:
        users, total = await SqlUserRepository(session).list(limit=limit, offset=offset)
    lines = [
        f"{u.id}\t{u.email}\t{'superuser' if u.is_superuser else 'user'}"
        f"\t{'active' if u.is_active else 'inactive'}"
        for u in users
    ]
    lines.append(f"({len(users)} of {total})")
    return "\n".join(lines)


Action = Callable[[Database], Awaitable[str]]


async def _with_db(settings: Settings, action: Action) -> str:
    db = Database(settings.database_url, echo=settings.db_echo)
    try:
        return await action(db)
    finally:
        await db.dispose()


def main(argv: Sequence[str] | None = None, settings: Settings | None = None) -> int:
    args = _parser().parse_args(argv)
    settings = settings or get_settings()

    action: Action
    if args.command == "create-superuser":
        password = _read_password()
        if len(password) < MIN_PASSWORD_LENGTH:
            print(
                f"error: password must be at least {MIN_PASSWORD_LENGTH} characters",
                file=sys.stderr,
            )
            return 1
        action = partial(
            _create_superuser,
            settings=settings,
            email=args.email,
            password=password,
            full_name=args.full_name,
        )
    else:
        action = partial(_list_users, limit=args.limit, offset=args.offset)

    try:
        print(asyncio.run(_with_db(settings, action)))
    except AppError as exc:
        print(f"error: {exc.detail}", file=sys.stderr)
        return 1
    return 0
