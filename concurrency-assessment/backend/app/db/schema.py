"""Database schema.

``strict=True`` (the fixed service) adds the constraints that make
inconsistent states impossible rather than merely unlikely:
    * UNIQUE(conversation_id, seq) - no duplicated/overwritten turns
    * UNIQUE(op_key) on the credit ledger - a retried tool call cannot be
      applied twice
    * idempotency keys table - a retried HTTP request returns the stored
      response instead of re-running the AI pipeline

``strict=False`` is the legacy schema, kept so the original bugs can be
reproduced and measured by the same consistency checks.
"""

from __future__ import annotations

from sqlalchemy import (
    Column,
    Float,
    ForeignKey,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
)

from app.db.engine import Database


def build_metadata(strict: bool) -> MetaData:
    md = MetaData()
    Table(
        "customers",
        md,
        Column("id", String, primary_key=True),
        Column("name", String, nullable=False),
        Column("tier", String, nullable=False),
        Column("marker", String, nullable=False, unique=True),
        Column("credit_balance", Integer, nullable=False, default=0),
        Column("version", Integer, nullable=False, default=0),
        Column("created_at", Float, nullable=False),
    )
    Table(
        "conversations",
        md,
        Column("id", String, primary_key=True),
        Column("customer_id", String, ForeignKey("customers.id"), nullable=False, index=True),
        Column("version", Integer, nullable=False, default=0),
        Column("created_at", Float, nullable=False),
        Column("updated_at", Float, nullable=False),
    )
    msg_args: list = [
        Column("id", Integer, primary_key=True, autoincrement=True),
        Column("conversation_id", String, ForeignKey("conversations.id"), nullable=False, index=True),
        Column("seq", Integer, nullable=False),
        Column("role", String, nullable=False),
        Column("content", Text, nullable=False),
        Column("request_id", String, nullable=False),
        Column("created_at", Float, nullable=False),
    ]
    if strict:
        msg_args.append(UniqueConstraint("conversation_id", "seq", name="uq_message_seq"))
    Table("messages", md, *msg_args)

    Table(
        "credit_ledger",
        md,
        Column("id", Integer, primary_key=True, autoincrement=True),
        Column("customer_id", String, ForeignKey("customers.id"), nullable=False, index=True),
        Column("amount", Integer, nullable=False),
        Column("op_key", String, nullable=False, unique=strict),
        Column("request_id", String, nullable=False),
        Column("created_at", Float, nullable=False),
    )
    if strict:
        Table(
            "conversation_leases",
            md,
            Column("conversation_id", String, primary_key=True),
            Column("owner", String, nullable=False),
            Column("expires_at", Float, nullable=False),
        )
        Table(
            "idempotency_keys",
            md,
            Column("customer_id", String, primary_key=True),
            Column("key", String, primary_key=True),
            Column("conversation_id", String, nullable=False),
            Column("response_json", Text, nullable=False),
            Column("created_at", Float, nullable=False),
        )
    return md


STRICT_METADATA = build_metadata(strict=True)
LEGACY_METADATA = build_metadata(strict=False)


async def init_schema(db: Database, metadata: MetaData) -> None:
    """Idempotent. Runs inside BEGIN IMMEDIATE so several workers starting at
    the same moment cannot race on 'CREATE TABLE'."""

    async def _create(conn):  # type: ignore[no-untyped-def]
        await conn.run_sync(metadata.create_all)

    await db.run_write(_create)
