"""Unit tests for the building blocks of the isolation design."""

from __future__ import annotations

import asyncio
import dataclasses
import random

import pytest
from pydantic import ValidationError

from app.ai.agent import SupportAgent, build_agent
from app.ai.llm import FakeLLM
from app.ai.tools import route
from app.config import TIER_POLICIES, Settings
from app.context import IsolationViolation, RequestContext, assert_customer, bind, current
from app.db.engine import Database
from app.db.schema import STRICT_METADATA, init_schema
from app.repositories import Repositories
from app.repositories.models import Customer
from app.services.leases import LeaseManager


def _ctx(cid: str) -> RequestContext:
    return RequestContext(
        request_id=f"r-{cid}", customer_id=cid, conversation_id=f"c-{cid}",
        idempotency_key=f"k-{cid}", tier="standard", policy=TIER_POLICIES["standard"], worker="t",
    )


# --------------------------------------------------------------- config ----
def test_settings_are_immutable() -> None:
    s = Settings()
    with pytest.raises(ValidationError):
        s.db_path = "other.db"  # type: ignore[misc]


def test_tier_policies_are_read_only() -> None:
    with pytest.raises(TypeError):
        TIER_POLICIES["standard"] = TIER_POLICIES["premium"]  # type: ignore[index]
    with pytest.raises(dataclasses.FrozenInstanceError):
        TIER_POLICIES["standard"].max_balance = 10**9  # type: ignore[misc]


# -------------------------------------------------------------- context ----
async def test_context_is_isolated_per_task() -> None:
    seen: dict[str, str] = {}

    async def worker(cid: str) -> None:
        with bind(_ctx(cid)):
            for _ in range(5):
                await asyncio.sleep(random.random() / 100)
                ctx = current()
                assert ctx is not None
                seen.setdefault(cid, ctx.customer_id)
                assert ctx.customer_id == cid

    await asyncio.gather(*(worker(f"cust{i}") for i in range(50)))
    assert seen == {f"cust{i}": f"cust{i}" for i in range(50)}
    assert current() is None


def test_assert_customer_blocks_cross_customer_writes() -> None:
    with bind(_ctx("alice")):
        assert_customer("alice")
        with pytest.raises(IsolationViolation):
            assert_customer("bob")


# ---------------------------------------------------------------- agent ----
def test_agent_is_built_per_request_and_checks_customer() -> None:
    llm = FakeLLM(0, 0)
    cust = Customer("alice", "Alice", "standard", "CANARY-A", 0, 0)
    a1 = build_agent(_ctx("alice"), cust, llm, repos=None)  # type: ignore[arg-type]
    a2 = build_agent(_ctx("alice"), cust, llm, repos=None)  # type: ignore[arg-type]
    assert a1 is not a2
    with pytest.raises(ValueError):
        SupportAgent(_ctx("bob"), cust, llm, repos=None)  # type: ignore[arg-type]
    with pytest.raises(AttributeError):
        a1.memory = []  # type: ignore[attr-defined]  # __slots__: no ad-hoc state


def test_router() -> None:
    assert [c.name for c in route("please add 30 credit")] == ["add_credit"]
    assert route("add 5 and refund 7")[1].args["amount"] == 7
    assert [c.name for c in route("what's my balance?")] == ["get_balance"]
    assert route("hello") == ()


# --------------------------------------------------------- repositories ----
@pytest.fixture
async def repos_and_db(tmp_path):  # type: ignore[no-untyped-def]
    db = Database(str(tmp_path / "u.db"))
    await init_schema(db, STRICT_METADATA)
    yield Repositories.build(db), db
    await db.dispose()


async def test_add_credit_is_atomic_and_idempotent(repos_and_db) -> None:  # type: ignore[no-untyped-def]
    repos, _ = repos_and_db
    c = await repos.customers.create("Ann", "standard")
    results = await asyncio.gather(
        *(repos.customers.add_credit(c.id, 10, f"op{i}", f"r{i}", max_balance=200) for i in range(40))
    )
    applied = [r for r in results if r.applied]
    assert len(applied) == 20  # 20 * 10 = 200 = max_balance, the rest refused
    assert await repos.customers.get_balance(c.id) == 200
    again = await repos.customers.add_credit(c.id, 10, "op0", "r0", max_balance=200)
    assert again.replayed and again.balance == 200


async def test_lease_is_exclusive_and_expires(repos_and_db) -> None:  # type: ignore[no-untyped-def]
    _, db = repos_and_db
    leases = LeaseManager(db, ttl_s=0.3, wait_timeout_s=1)
    assert await leases.try_acquire("conv", "w1")
    assert not await leases.try_acquire("conv", "w2")
    assert await leases.try_acquire("other-conv", "w2")  # other conversations unaffected
    await asyncio.sleep(0.35)
    assert await leases.try_acquire("conv", "w2")  # expired lease can be taken over
    await leases.release("conv", "w1")  # stale owner cannot release it
    assert not await leases.try_acquire("conv", "w3")
