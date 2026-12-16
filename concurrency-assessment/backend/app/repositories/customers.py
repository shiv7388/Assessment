"""Single owner of customer business state (profile + credit balance).

The credit balance used to be held in three places (agent memory, a tool
cache and the DB) with read-modify-write updates. Now only this repository
writes it, and only with one atomic, relative UPDATE inside a single
transaction that also writes the ledger row.
"""

from __future__ import annotations

import secrets
import time
import uuid

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.context import assert_customer
from app.db.engine import Database
from app.repositories.models import CreditResult, Customer

_COLS = "id, name, tier, marker, credit_balance, version"


def _row_to_customer(row) -> Customer:  # type: ignore[no-untyped-def]
    return Customer(
        id=row.id,
        name=row.name,
        tier=row.tier,
        marker=row.marker,
        credit_balance=row.credit_balance,
        version=row.version,
    )


class CustomerRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def create(self, name: str, tier: str) -> Customer:
        cid = uuid.uuid4().hex[:12]
        marker = f"CANARY-{secrets.token_hex(4).upper()}"

        async def _tx(conn: AsyncConnection) -> None:
            await conn.execute(
                text(
                    "INSERT INTO customers (id, name, tier, marker, credit_balance, version, created_at)"
                    " VALUES (:id, :name, :tier, :marker, 0, 0, :now)"
                ),
                {"id": cid, "name": name, "tier": tier, "marker": marker, "now": time.time()},
            )

        await self._db.run_write(_tx)
        return Customer(cid, name, tier, marker, 0, 0)

    async def get(self, customer_id: str) -> Customer | None:
        async with self._db.read() as conn:
            row = (
                await conn.execute(
                    text(f"SELECT {_COLS} FROM customers WHERE id = :id"), {"id": customer_id}
                )
            ).first()
        return _row_to_customer(row) if row else None

    async def list(self, limit: int = 100) -> list[Customer]:
        async with self._db.read() as conn:
            rows = (
                await conn.execute(
                    text(f"SELECT {_COLS} FROM customers ORDER BY created_at DESC LIMIT :n"),
                    {"n": limit},
                )
            ).all()
        return [_row_to_customer(r) for r in rows]

    async def add_credit(
        self,
        customer_id: str,
        amount: int,
        op_key: str,
        request_id: str,
        max_balance: int,
    ) -> CreditResult:
        """Atomically add credit and record it in the ledger.

        * Relative update (``balance = balance + :amount``): no lost updates.
        * Limit checked in the same statement: no check-then-act race.
        * ``op_key`` is unique: a retried request cannot apply credit twice.
        """
        assert_customer(customer_id)

        async def _tx(conn: AsyncConnection) -> CreditResult:
            existing = (
                await conn.execute(
                    text("SELECT 1 FROM credit_ledger WHERE op_key = :k"), {"k": op_key}
                )
            ).first()
            if existing:
                bal = await self._balance(conn, customer_id)
                return CreditResult(applied=True, balance=bal, replayed=True)

            res = await conn.execute(
                text(
                    "UPDATE customers SET credit_balance = credit_balance + :amt,"
                    " version = version + 1"
                    " WHERE id = :id AND credit_balance + :amt <= :max"
                ),
                {"amt": amount, "id": customer_id, "max": max_balance},
            )
            if res.rowcount == 0:
                bal = await self._balance(conn, customer_id)
                return CreditResult(
                    applied=False, balance=bal, reason=f"would exceed max balance {max_balance}"
                )
            await conn.execute(
                text(
                    "INSERT INTO credit_ledger (customer_id, amount, op_key, request_id, created_at)"
                    " VALUES (:cid, :amt, :k, :rid, :now)"
                ),
                {"cid": customer_id, "amt": amount, "k": op_key, "rid": request_id, "now": time.time()},
            )
            bal = await self._balance(conn, customer_id)
            return CreditResult(applied=True, balance=bal)

        return await self._db.run_write(_tx)

    async def get_balance(self, customer_id: str) -> int:
        async with self._db.read() as conn:
            return await self._balance(conn, customer_id)

    @staticmethod
    async def _balance(conn: AsyncConnection, customer_id: str) -> int:
        row = (
            await conn.execute(
                text("SELECT credit_balance FROM customers WHERE id = :id"), {"id": customer_id}
            )
        ).first()
        return int(row.credit_balance) if row else 0
