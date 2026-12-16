"""SQLite access layer (SQLAlchemy 2.0 async + aiosqlite).

Concurrency rules for SQLite, all enforced here:

* WAL journal mode: readers never block the writer and vice versa.
* busy_timeout: a writer waits for the write lock instead of failing at once.
* ``write()`` transactions start with ``BEGIN IMMEDIATE`` so the write lock is
  taken up front. A deferred BEGIN that later upgrades to a write can fail
  with SQLITE_BUSY in ways busy_timeout cannot fix.
* Transactions are short. The service NEVER holds a transaction open across
  an LLM call; SQLite has a single writer, so that would serialise every
  customer behind one AI call.

Swapping to Postgres means changing the URL and dropping the SQLite pragmas.
"""

from __future__ import annotations

import asyncio
import random
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, TypeVar

from sqlalchemy import event
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

T = TypeVar("T")

_WRITE_FLAG = "app_write_txn"


class Database:
    def __init__(self, path: str, busy_timeout_ms: int = 15000) -> None:
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.engine: AsyncEngine = create_async_engine(
            f"sqlite+aiosqlite:///{path}",
            pool_size=20,
            max_overflow=20,
            pool_timeout=60,
        )
        sync_engine = self.engine.sync_engine

        @event.listens_for(sync_engine, "connect")
        def _on_connect(dbapi_conn: Any, _record: Any) -> None:
            # Let us emit BEGIN ourselves (see _on_begin).
            dbapi_conn.isolation_level = None
            cur = dbapi_conn.cursor()
            cur.execute(f"PRAGMA busy_timeout={int(busy_timeout_ms)}")
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA synchronous=NORMAL")
            cur.execute("PRAGMA foreign_keys=ON")
            cur.close()

        @event.listens_for(sync_engine, "begin")
        def _on_begin(conn: Any) -> None:
            if conn.get_execution_options().get(_WRITE_FLAG):
                conn.exec_driver_sql("BEGIN IMMEDIATE")
            else:
                conn.exec_driver_sql("BEGIN")

    @asynccontextmanager
    async def read(self) -> AsyncIterator[AsyncConnection]:
        """Short read transaction: a consistent snapshot in WAL mode."""
        async with self.engine.connect() as conn:
            async with conn.begin():
                yield conn

    @asynccontextmanager
    async def write(self) -> AsyncIterator[AsyncConnection]:
        """Short write transaction (BEGIN IMMEDIATE). Commits on success."""
        async with self.engine.connect() as conn:
            await conn.execution_options(**{_WRITE_FLAG: True})
            async with conn.begin():
                yield conn

    async def run_write(
        self, fn: Callable[[AsyncConnection], Awaitable[T]], retries: int = 6
    ) -> T:
        """Run ``fn`` in a write transaction, retrying 'database is locked'.

        ``fn`` must be safe to re-run: it is the whole transaction, and a
        failed attempt is rolled back before the retry.
        """
        for attempt in range(retries):
            try:
                async with self.write() as conn:
                    return await fn(conn)
            except OperationalError as exc:
                if "locked" not in str(exc).lower() or attempt == retries - 1:
                    raise
                await asyncio.sleep((2**attempt) * 0.02 + random.random() * 0.05)
        raise RuntimeError("unreachable")

    async def dispose(self) -> None:
        await self.engine.dispose()
