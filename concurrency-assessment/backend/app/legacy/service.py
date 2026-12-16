"""LEGACY BASELINE - intentionally unsafe. Do not copy this code.

This reproduces the system described in the assessment brief: it passes
sequential tests but leaks state between conversations under concurrent load.
It is kept so the bugs can be demonstrated and measured side by side with the
fixed implementation (see tests/concurrency/test_legacy_reproduction.py and
the "Legacy" switch in the frontend's Concurrency Lab).

Each bug is tagged with an ID used in docs/ROOT_CAUSE.md:

  L1  Shared singleton agent with per-request attributes (self.customer)
  L2  Shared agent memory list (conversation memory of all customers)
  L3  Shared tool instance with bound state (self.customer_id)
  L4  Mutable global config changed per request and never restored
  L5  threading.local used as "request-local" storage under asyncio
  L6  lru_cache returning a mutable per-customer dict (plus blocking I/O)
  L7  Duplicated credit balance (agent memory, tool cache, DB) with
      read-modify-write absolute UPDATE -> lost updates
  L8  "Concurrency-safe" lock that is created per call (protects nothing),
      and would be per-process even if it were shared
  L9  Message seq computed as COUNT(*)+1 without a unique constraint
"""

from __future__ import annotations

import asyncio
import sqlite3
import threading
import time
import uuid
from functools import lru_cache

from sqlalchemy import text

from app.ai.llm import LLMRegistry, Prompt
from app.ai.tools import route
from app.api.schemas import ChatRequest, ChatResponse, ToolCallOut
from app.config import worker_id
from app.db.engine import Database
from app.errors import NotFound

# --- L4: "global configuration" that request code is allowed to edit --------
SETTINGS: dict = {"tone": "friendly", "max_single_credit": 50, "max_balance": 200}
_DEFAULT_SETTINGS = dict(SETTINGS)

# --- L5: "thread-safe request-local storage" ---------------------------------
# NOTE: threading.local is thread-safe, so each request gets its own copy.
# (It is not: every asyncio task runs on the same thread.)
_request_local = threading.local()

_LEGACY_DB_PATH: str = ""


# --- L6: cached profile loader -----------------------------------------------
@lru_cache(maxsize=1024)
def load_profile(customer_id: str) -> dict:
    """Cached for performance. Returns a dict that callers mutate (!) and that
    is per-process, so each worker has its own, diverging copy."""
    conn = sqlite3.connect(_LEGACY_DB_PATH, timeout=15)  # blocking I/O on the event loop
    try:
        row = conn.execute(
            "SELECT id, name, tier, marker, credit_balance FROM customers WHERE id = ?",
            (customer_id,),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        raise NotFound("customer not found")
    return {"id": row[0], "name": row[1], "tier": row[2], "marker": row[3], "credit_balance": row[4]}


class LegacyCreditTool:
    """Concurrency-safe credit tool."""  # (it is not - see L3, L7, L8)

    def __init__(self) -> None:
        self.customer_id: str | None = None  # L3
        self.balance_cache: dict[str, int] = {}  # L7 (second copy of the balance)

    def bind(self, customer_id: str) -> None:
        self.customer_id = customer_id

    async def add_credit(self, db: Database, amount: int, request_id: str) -> ToolCallOut:
        # L8: "concurrency-safe" - but a new Lock per call excludes nobody.
        async with asyncio.Lock():
            profile = load_profile(self.customer_id)  # type: ignore[arg-type]
            current = self.balance_cache.get(self.customer_id, profile["credit_balance"])  # type: ignore[arg-type]
            if amount > SETTINGS["max_single_credit"]:
                return ToolCallOut(name="add_credit", ok=False,
                                   message=f"I can't add {amount} credit; the limit per request is {SETTINGS['max_single_credit']}.",
                                   data={"amount": amount, "applied": False})
            if current + amount > SETTINGS["max_balance"]:
                return ToolCallOut(name="add_credit", ok=False,
                                   message=f"I can't add {amount} credit: would exceed max balance {SETTINGS['max_balance']}.",
                                   data={"amount": amount, "applied": False})
            await asyncio.sleep(0.005)  # e.g. fraud check / audit call
            new_balance = current + amount
            async with db.write() as conn:
                # L7: absolute write of a value computed from a stale copy.
                await conn.execute(
                    text("UPDATE customers SET credit_balance = :b WHERE id = :id"),
                    {"b": new_balance, "id": self.customer_id},  # L3: may be another customer by now
                )
                await conn.execute(
                    text("INSERT INTO credit_ledger (customer_id, amount, op_key, request_id, created_at)"
                         " VALUES (:cid, :amt, :k, :rid, :now)"),
                    {"cid": self.customer_id, "amt": amount, "k": request_id, "rid": request_id, "now": time.time()},
                )
            self.balance_cache[self.customer_id] = new_balance  # type: ignore[index]
            profile["credit_balance"] = new_balance
            return ToolCallOut(name="add_credit", ok=True,
                               message=f"Added {amount} credit. New balance is {new_balance}.",
                               data={"amount": amount, "applied": True, "balance": new_balance})


class LegacySupportAgent:
    """Shared support agent. Thread-safe: each request sets its own customer
    before running."""  # (it is not - see L1, L2)

    def __init__(self, llm_registry: LLMRegistry) -> None:
        self.llm_registry = llm_registry
        self.customer: dict | None = None  # L1
        self.memory: list[dict] = []  # L2
        self.tool = LegacyCreditTool()

    async def _load_history(self, db: Database, conversation_id: str) -> int:
        async with db.read() as conn:
            return (await conn.execute(
                text("SELECT COUNT(*) FROM messages WHERE conversation_id = :id"), {"id": conversation_id}
            )).scalar_one()

    async def run(self, db: Database, customer_id: str, conversation_id: str, message: str,
                  request_id: str) -> tuple[str, list[ToolCallOut]]:
        _request_local.customer_id = customer_id  # L5
        self.customer = load_profile(customer_id)  # L1
        if self.customer["tier"] == "premium":
            SETTINGS.update(tone="concierge", max_single_credit=500, max_balance=2000)  # L4 (never restored)
        self.tool.bind(customer_id)  # L3
        self.memory.append({"role": "user", "content": message})  # L2

        # Load stored history before planning. This await is where other
        # requests run and overwrite self.customer / self.memory / SETTINGS.
        await self._load_history(db, conversation_id)

        results: list[ToolCallOut] = []
        for call in route(message):
            if call.name == "add_credit":
                results.append(await self.tool.add_credit(db, int(call.args["amount"]), request_id))
            else:
                bal = load_profile(_request_local.customer_id)["credit_balance"]  # L5 + L6
                results.append(ToolCallOut(name="get_balance", ok=True, message=f"Your credit balance is {bal}.",
                                           data={"balance": bal}))
        prompt = Prompt(
            system=f"You are a support assistant for {self.customer['name']}.",
            messages=tuple(self.memory[-20:]),  # L2: other customers' messages included
            tool_messages=tuple(r.message for r in results),
        )
        body = await self.llm_registry.get().complete(prompt)
        # L1/L4: greeting built from shared state AFTER the await.
        reply = f"[{SETTINGS['tone']}] Hi {self.customer['name']} ({self.customer['marker']}). {body}"
        self.memory.append({"role": "assistant", "content": reply})
        return reply, results


class LegacyChatService:
    def __init__(self, db: Database, llm_registry: LLMRegistry) -> None:
        global _LEGACY_DB_PATH
        _LEGACY_DB_PATH = db.path
        self.db = db
        self.agent = LegacySupportAgent(llm_registry)  # one agent for every request

    async def create_customer(self, name: str, tier: str) -> dict:
        cid = uuid.uuid4().hex[:12]
        marker = f"CANARY-{uuid.uuid4().hex[:8].upper()}"
        async with self.db.write() as conn:
            await conn.execute(
                text("INSERT INTO customers (id, name, tier, marker, credit_balance, version, created_at)"
                     " VALUES (:id, :n, :t, :m, 0, 0, :now)"),
                {"id": cid, "n": name, "t": tier, "m": marker, "now": time.time()},
            )
        return {"id": cid, "name": name, "tier": tier, "marker": marker, "credit_balance": 0}

    async def handle(self, req: ChatRequest, request_id: str) -> ChatResponse:
        conversation_id = req.conversation_id or uuid.uuid4().hex
        async with self.db.write() as conn:
            await conn.execute(
                text("INSERT OR IGNORE INTO conversations (id, customer_id, version, created_at, updated_at)"
                     " VALUES (:id, :cid, 0, :now, :now)"),
                {"id": conversation_id, "cid": req.customer_id, "now": time.time()},
            )
        reply, results = await self.agent.run(self.db, req.customer_id, conversation_id, req.message, request_id)

        # L9: seq = COUNT(*)+1, read and written in separate transactions.
        async with self.db.read() as conn:
            count = (await conn.execute(
                text("SELECT COUNT(*) FROM messages WHERE conversation_id = :id"), {"id": conversation_id}
            )).scalar_one()
        await asyncio.sleep(0.002)  # e.g. moderation check before persisting
        async with self.db.write() as conn:
            for i, (role, content) in enumerate((("user", req.message), ("assistant", reply)), start=1):
                await conn.execute(
                    text("INSERT INTO messages (conversation_id, seq, role, content, request_id, created_at)"
                         " VALUES (:id, :seq, :role, :c, :rid, :now)"),
                    {"id": conversation_id, "seq": count + i, "role": role, "c": content,
                     "rid": request_id, "now": time.time()},
                )
        return ChatResponse(
            request_id=request_id, conversation_id=conversation_id, customer_id=req.customer_id,
            reply=reply, served_by=worker_id(), mode="legacy", tool_calls=results,
        )


def reset_legacy_globals() -> None:
    """Test helper: legacy state lives in module globals."""
    SETTINGS.clear()
    SETTINGS.update(_DEFAULT_SETTINGS)
    load_profile.cache_clear()
