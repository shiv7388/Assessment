"""Per-conversation lease: a lock that works across worker processes.

Why not ``asyncio.Lock``/``threading.Lock``? Those only exist inside one
process; with several workers behind the load balancer, two requests for the
same conversation can land on different processes. The lease lives in the
shared database instead.

Scope is ONE conversation. Different conversations (and so different
customers) never wait on each other, so the AI pipeline is not serialised
globally. The lease has a TTL, so a crashed worker cannot leave a
conversation locked forever. If a lease ever expires mid-request, the
optimistic version check in ConversationRepository.append_turn is the
backstop.
"""

from __future__ import annotations

import asyncio
import random
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.db.engine import Database
from app.errors import ConversationBusy


class LeaseManager:
    def __init__(self, db: Database, ttl_s: float = 30.0, wait_timeout_s: float = 30.0) -> None:
        self._db = db
        self._ttl = ttl_s
        self._wait = wait_timeout_s

    async def try_acquire(self, conversation_id: str, owner: str) -> bool:
        now = time.time()

        async def _tx(conn: AsyncConnection) -> bool:
            await conn.execute(
                text(
                    "INSERT INTO conversation_leases (conversation_id, owner, expires_at)"
                    " VALUES (:c, :o, :e)"
                    " ON CONFLICT(conversation_id) DO UPDATE"
                    " SET owner = excluded.owner, expires_at = excluded.expires_at"
                    " WHERE conversation_leases.expires_at < :now"
                ),
                {"c": conversation_id, "o": owner, "e": now + self._ttl, "now": now},
            )
            row = (
                await conn.execute(
                    text("SELECT owner FROM conversation_leases WHERE conversation_id = :c"),
                    {"c": conversation_id},
                )
            ).first()
            return bool(row and row.owner == owner)

        return await self._db.run_write(_tx)

    async def release(self, conversation_id: str, owner: str) -> None:
        async def _tx(conn: AsyncConnection) -> None:
            await conn.execute(
                text("DELETE FROM conversation_leases WHERE conversation_id = :c AND owner = :o"),
                {"c": conversation_id, "o": owner},
            )

        await self._db.run_write(_tx)

    @asynccontextmanager
    async def hold(self, conversation_id: str, owner: str) -> AsyncIterator[None]:
        deadline = time.monotonic() + self._wait
        delay = 0.01
        while not await self.try_acquire(conversation_id, owner):
            if time.monotonic() >= deadline:
                raise ConversationBusy(conversation_id)
            await asyncio.sleep(delay + random.random() * delay)
            delay = min(delay * 1.5, 0.2)
        try:
            yield
        finally:
            await asyncio.shield(self.release(conversation_id, owner))
