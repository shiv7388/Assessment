"""Single owner of conversation state (history + version).

Agent "memory" is not a source of truth any more: it is rebuilt from this
repository for every request and discarded afterwards.
"""

from __future__ import annotations

import json
import time

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.context import assert_customer
from app.db.engine import Database
from app.errors import NotFound, VersionConflict
from app.repositories.models import ConversationSnapshot, Message


class ConversationRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def get_or_create(
        self, conversation_id: str, customer_id: str, history_window: int = 20
    ) -> ConversationSnapshot:
        assert_customer(customer_id)
        now = time.time()

        async def _tx(conn: AsyncConnection) -> None:
            await conn.execute(
                text(
                    "INSERT OR IGNORE INTO conversations (id, customer_id, version, created_at, updated_at)"
                    " VALUES (:id, :cid, 0, :now, :now)"
                ),
                {"id": conversation_id, "cid": customer_id, "now": now},
            )

        await self._db.run_write(_tx)
        snap = await self.get(conversation_id, customer_id, history_window)
        if snap is None:
            # The id exists but belongs to another customer. Report "not
            # found" so we don't reveal that the conversation exists.
            raise NotFound("conversation not found")
        return snap

    async def get(
        self, conversation_id: str, customer_id: str, history_window: int = 200
    ) -> ConversationSnapshot | None:
        async with self._db.read() as conn:
            conv = (
                await conn.execute(
                    text(
                        "SELECT id, customer_id, version FROM conversations"
                        " WHERE id = :id AND customer_id = :cid"
                    ),
                    {"id": conversation_id, "cid": customer_id},
                )
            ).first()
            if conv is None:
                return None
            rows = (
                await conn.execute(
                    text(
                        "SELECT seq, role, content, request_id FROM messages"
                        " WHERE conversation_id = :id ORDER BY seq DESC LIMIT :n"
                    ),
                    {"id": conversation_id, "n": history_window},
                )
            ).all()
        msgs = tuple(
            Message(seq=r.seq, role=r.role, content=r.content, request_id=r.request_id)
            for r in reversed(rows)
        )
        return ConversationSnapshot(
            id=conv.id, customer_id=conv.customer_id, version=conv.version, messages=msgs
        )

    async def append_turn(
        self,
        *,
        conversation_id: str,
        customer_id: str,
        expected_version: int,
        user_message: str,
        reply: str,
        request_id: str,
        idempotency_key: str,
        response: dict,
    ) -> int:
        """Append user + assistant messages with an optimistic version check.

        Everything (version bump, both messages, idempotency record) commits
        in one short transaction, or nothing does.
        """
        assert_customer(customer_id)
        now = time.time()

        async def _tx(conn: AsyncConnection) -> int:
            res = await conn.execute(
                text(
                    "UPDATE conversations SET version = version + 1, updated_at = :now"
                    " WHERE id = :id AND customer_id = :cid AND version = :v"
                ),
                {"now": now, "id": conversation_id, "cid": customer_id, "v": expected_version},
            )
            if res.rowcount == 0:
                raise VersionConflict(
                    f"conversation {conversation_id} changed since version {expected_version}"
                )
            row = (
                await conn.execute(
                    text("SELECT COALESCE(MAX(seq), 0) AS s FROM messages WHERE conversation_id = :id"),
                    {"id": conversation_id},
                )
            ).first()
            seq = int(row.s) if row else 0
            for role, content in (("user", user_message), ("assistant", reply)):
                seq += 1
                await conn.execute(
                    text(
                        "INSERT INTO messages (conversation_id, seq, role, content, request_id, created_at)"
                        " VALUES (:id, :seq, :role, :content, :rid, :now)"
                    ),
                    {"id": conversation_id, "seq": seq, "role": role, "content": content,
                     "rid": request_id, "now": now},
                )
            await conn.execute(
                text(
                    "INSERT INTO idempotency_keys (customer_id, key, conversation_id, response_json, created_at)"
                    " VALUES (:cid, :k, :conv, :resp, :now)"
                ),
                {"cid": customer_id, "k": idempotency_key, "conv": conversation_id,
                 "resp": json.dumps(response), "now": now},
            )
            return expected_version + 1

        return await self._db.run_write(_tx)


class IdempotencyRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def get(self, customer_id: str, key: str) -> dict | None:
        async with self._db.read() as conn:
            row = (
                await conn.execute(
                    text(
                        "SELECT response_json FROM idempotency_keys"
                        " WHERE customer_id = :cid AND key = :k"
                    ),
                    {"cid": customer_id, "k": key},
                )
            ).first()
        return json.loads(row.response_json) if row else None
