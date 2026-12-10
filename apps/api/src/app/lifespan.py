from __future__ import annotations

import logging

from fastapi import FastAPI

from rio_adapters import Base, build_auth_service
from rio_core.config import Settings
from rio_db import Database
from rio_web import database_lifespan

log = logging.getLogger(__name__)


async def _seed_superuser(app: FastAPI, db: Database) -> None:
    settings: Settings = app.state.settings
    if not (settings.first_superuser_email and settings.first_superuser_password):
        return
    async with db.session() as session:
        auth = build_auth_service(
            session,
            secret=settings.secret_key.get_secret_value(),
            expire_minutes=settings.access_token_expire_minutes,
        )
        created = await auth.ensure_superuser(
            email=settings.first_superuser_email,
            password=settings.first_superuser_password.get_secret_value(),
        )
    if created:
        log.info("seeded first superuser")


lifespan = database_lifespan(metadata=Base.metadata, on_start=_seed_superuser)
