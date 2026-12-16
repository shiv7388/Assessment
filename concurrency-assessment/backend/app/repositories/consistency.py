"""Invariant checks over the stored data, used by tests, Locust runs and the
frontend. The same checks run against the legacy and the fixed databases so
the difference can be measured, not just claimed."""

from __future__ import annotations

from sqlalchemy import text

from app.config import TIER_POLICIES
from app.db.engine import Database


async def check_consistency(db: Database) -> dict:
    async with db.read() as conn:
        dup_seq = (
            await conn.execute(
                text(
                    "SELECT COUNT(*) AS n FROM (SELECT conversation_id, seq FROM messages"
                    " GROUP BY conversation_id, seq HAVING COUNT(*) > 1)"
                )
            )
        ).scalar_one()
        seq_gaps = (
            await conn.execute(
                text(
                    "SELECT COUNT(*) AS n FROM (SELECT conversation_id FROM messages"
                    " GROUP BY conversation_id HAVING COUNT(DISTINCT seq) != MAX(seq))"
                )
            )
        ).scalar_one()
        balance_rows = (
            await conn.execute(
                text(
                    "SELECT c.id, c.tier, c.credit_balance, COALESCE(l.s, 0) AS ledger"
                    " FROM customers c LEFT JOIN"
                    " (SELECT customer_id, SUM(amount) AS s FROM credit_ledger GROUP BY customer_id) l"
                    " ON l.customer_id = c.id"
                )
            )
        ).all()
        totals = (
            await conn.execute(
                text(
                    "SELECT (SELECT COUNT(*) FROM customers) AS customers,"
                    " (SELECT COUNT(*) FROM conversations) AS conversations,"
                    " (SELECT COUNT(*) FROM messages) AS messages,"
                    " (SELECT COUNT(*) FROM credit_ledger) AS ledger_entries"
                )
            )
        ).first()

    balance_mismatch = [r.id for r in balance_rows if r.credit_balance != r.ledger]
    over_limit = [
        r.id
        for r in balance_rows
        if r.tier in TIER_POLICIES and r.credit_balance > TIER_POLICIES[r.tier].max_balance
    ]
    violations = {
        "duplicate_message_seq": int(dup_seq),
        "conversations_with_seq_gaps": int(seq_gaps),
        "balance_ledger_mismatch": len(balance_mismatch),
        "balance_over_tier_limit": len(over_limit),
    }
    return {
        "ok": all(v == 0 for v in violations.values()),
        "violations": violations,
        "examples": {"balance_ledger_mismatch": balance_mismatch[:5], "over_limit": over_limit[:5]},
        "totals": dict(totals._mapping) if totals else {},
    }
