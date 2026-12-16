"""Reproductions of the original failures against the LEGACY baseline.

These tests PASS when the bug IS observed. They prove the concurrency tests
can detect the failure modes in the brief, so the green results in
test_fixed_concurrency.py mean something. The same scenarios are run against
the fixed service there.
"""

from __future__ import annotations

import asyncio

import pytest

from tests.helpers import create_customers, run_many, run_session

pytestmark = pytest.mark.legacy


async def test_legacy_looks_correct_when_tested_sequentially(client) -> None:  # type: ignore[no-untyped-def]
    customers = await create_customers(client, 5, legacy=True)
    for c in customers:  # one at a time - the way it was originally tested
        rep = await run_session(client, c, customers, turns=3, legacy=True)
        assert rep.errors == []
    # Messages leak only through shared memory content, never via markers,
    # when nothing runs concurrently.
    check = (await client.get("/api/v1/legacy/consistency")).json()
    assert check["ok"], check


async def test_legacy_leaks_data_between_concurrent_customers(client) -> None:  # type: ignore[no-untyped-def]
    customers = await create_customers(client, 30, legacy=True)
    reports = await run_many(client, customers, turns=3, legacy=True)
    leaks = [lk for r in reports for lk in r.leaks]
    assert leaks, "expected cross-customer leaks in legacy mode"
    print(f"\nlegacy: {len(leaks)} leaked responses out of {30 * 3}; e.g. {leaks[0]}")


async def test_legacy_loses_concurrent_credit_updates(client) -> None:  # type: ignore[no-untyped-def]
    (cust,) = await create_customers(client, 1, legacy=True)
    await asyncio.gather(*(
        client.post("/api/v1/legacy/chat", json={"customer_id": cust["id"], "message": f"add 5 ({i})"})
        for i in range(30)
    ))
    check = (await client.get("/api/v1/legacy/consistency")).json()
    assert check["violations"]["balance_ledger_mismatch"] > 0, check
    print(f"\nlegacy credit check: {check['violations']}")


async def test_legacy_leaks_premium_policy_to_standard_customers(client) -> None:  # type: ignore[no-untyped-def]
    (premium,) = await create_customers(client, 1, tier="premium", legacy=True)
    (standard,) = await create_customers(client, 1, tier="standard", legacy=True)
    await client.post("/api/v1/legacy/chat", json={"customer_id": premium["id"], "message": "hi"})
    r = await client.post("/api/v1/legacy/chat", json={"customer_id": standard["id"], "message": "add 300"})
    body = r.json()
    assert body["tool_calls"][0]["data"]["applied"] is True  # the bug
    assert body["reply"].startswith("[concierge]")  # premium tone leaked too


async def test_legacy_duplicates_message_sequence_numbers(client) -> None:  # type: ignore[no-untyped-def]
    (cust,) = await create_customers(client, 1, legacy=True)
    await asyncio.gather(*(
        client.post("/api/v1/legacy/chat", json={
            "customer_id": cust["id"], "conversation_id": "legacy-shared", "message": f"m{i}"})
        for i in range(15)
    ))
    check = (await client.get("/api/v1/legacy/consistency")).json()
    assert check["violations"]["duplicate_message_seq"] > 0, check
