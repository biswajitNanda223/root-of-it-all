from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from sqlalchemy import MetaData, event, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import StaticPool


def _make_sqlite_transactional(engine: AsyncEngine, *, wal: bool) -> None:
    """Give SQLite real transactions.

    pysqlite's default is to *not* BEGIN until the first DML, so a SAVEPOINT issued first becomes the outermost
    transaction and its RELEASE silently COMMITS everything - breaking rollback (we lost an inbox row's rollback
    and with it a retry). The documented fix: take transaction control from the driver and BEGIN explicitly.
    IMMEDIATE takes the write lock up front, which avoids read->write upgrade deadlocks between our workers.
    """

    @event.listens_for(engine.sync_engine, "connect")
    def _connect(dbapi_connection, _record):  # type: ignore[no-untyped-def]
        dbapi_connection.isolation_level = None  # driver stops managing transactions
        if wal:
            cur = dbapi_connection.cursor()
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA synchronous=NORMAL")
            cur.close()

    @event.listens_for(engine.sync_engine, "begin")
    def _begin(conn):  # type: ignore[no-untyped-def]
        conn.exec_driver_sql("BEGIN IMMEDIATE")


class Database:
    """One engine per service (database-per-service). `session()` is the unit of work."""

    def __init__(self, url: str) -> None:
        kwargs: dict[str, object] = {}
        if url.startswith("sqlite"):
            if ":memory:" in url or url.endswith("sqlite+aiosqlite://"):
                kwargs.update(poolclass=StaticPool, connect_args={"check_same_thread": False})
            else:
                path = url.split("///", 1)[1]
                Path(path).parent.mkdir(parents=True, exist_ok=True)
                kwargs.update(connect_args={"timeout": 15})
        else:
            kwargs.update(pool_pre_ping=True)
        self.engine: AsyncEngine = create_async_engine(url, **kwargs)
        if url.startswith("sqlite"):
            _make_sqlite_transactional(
                self.engine, wal=":memory:" not in url and not url.endswith("sqlite+aiosqlite://")
            )
        self._factory = async_sessionmaker(self.engine, expire_on_commit=False)

    @asynccontextmanager
    async def session(self) -> AsyncIterator[AsyncSession]:
        """Commit on success, roll back on any error: state change + outbox rows are atomic."""
        async with self._factory() as session:
            try:
                yield session
                await session.commit()
            except BaseException:
                await session.rollback()
                raise

    async def create_all(self, *metadatas: MetaData) -> None:
        async with self.engine.begin() as conn:
            for md in metadatas:
                await conn.run_sync(md.create_all)

    async def ping(self) -> bool:
        async with self.engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True

    async def dispose(self) -> None:
        await self.engine.dispose()
