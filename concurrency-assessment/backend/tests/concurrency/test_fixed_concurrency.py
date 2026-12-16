"""Concurrency tests for the fixed service.

All requests run on one event loop through httpx.ASGITransport, so they
genuinely interleave at every await (FakeLLM latency, DB I/O). This is the
same execution model as one uvicorn worker under load.
"""

from __future__ import annotations

import asyncio
import time

from tests.helpers import create_customers, run_many

ROUNDS = 3


async def test_many_customers_never_see_each_other(client) -> None:  # type: ignore[no-untyped-def]
    for _ in range(ROUNDS):
        customers = await create_customers(client, 60)
        reports = await run_many(client, customers, turns=4)
        leaks = [lk for r in reports for lk in r.leaks]
        errors = [e for r in reports for e in r.errors]
        assert not errors, errors[:3]
        assert not leaks, leaks[:5]
        for rep, cust in zip(reports, customers, strict=True):
            msgs = (await client.get(
                f"/api/v1/conversations/{rep.conversation_id}/messages",
                params={"customer_id": cust["id"]},
            )).json()
            assert [m["seq"] for m in msgs] == list(range(1, 9))
            assert all(cust["name"] in m["content"] or m["role"] == "assistant" for m in msgs)
    check = (await client.get("/api/v1/consistency")).json()
    assert check["ok"], check


async def test_parallel_credits_for_one_customer_have_no_lost_updates(client) -> None:  # type: ignore[no-untyped-def]
    (cust,) = await create_customers(client, 1, tier="premium")
    n, amount = 40, 10

    async def credit(i: int) -> dict:
        r = await client.post("/api/v1/chat", json={
            "customer_id": cust["id"], "message": f"add {amount} credit please ({i})",
        })
        assert r.status_code == 200, r.text
        return r.json()

    results = await asyncio.gather(*(credit(i) for i in range(n)))
    assert all(r["tool_calls"][0]["data"]["applied"] for r in results)
    balance = (await client.get(f"/api/v1/customers/{cust['id']}")).json()["credit_balance"]
    assert balance == n * amount
    check = (await client.get("/api/v1/consistency")).json()
    assert check["ok"], check


async def test_parallel_messages_in_one_conversation_are_ordered(client) -> None:  # type: ignore[no-untyped-def]
    (cust,) = await create_customers(client, 1)
    conv = "shared-conv-1"

    async def send(i: int) -> int:
        r = await client.post("/api/v1/chat", json={
            "customer_id": cust["id"], "conversation_id": conv, "message": f"msg {i}",
        })
        return r.status_code

    codes = await asyncio.gather(*(send(i) for i in range(25)))
    assert codes == [200] * 25
    msgs = (await client.get(f"/api/v1/conversations/{conv}/messages",
                             params={"customer_id": cust["id"]})).json()
    assert [m["seq"] for m in msgs] == list(range(1, 51))
    # each request's user/assistant pair is adjacent (no interleaved writes)
    for i in range(0, 50, 2):
        assert msgs[i]["role"] == "user" and msgs[i + 1]["role"] == "assistant"
        assert msgs[i]["request_id"] == msgs[i + 1]["request_id"]


async def test_tier_policy_never_leaks_between_customers(client) -> None:  # type: ignore[no-untyped-def]
    premium = await create_customers(client, 10, tier="premium")
    standard = await create_customers(client, 10, tier="standard")

    async def ask(c: dict) -> dict:
        r = await client.post("/api/v1/chat", json={"customer_id": c["id"], "message": "add 300"})
        return r.json()

    for _ in range(ROUNDS):
        res = await asyncio.gather(*(ask(c) for c in premium + standard))
        for c, body in zip(premium + standard, res, strict=True):
            applied = body["tool_calls"][0]["data"]["applied"]
            if c["tier"] == "premium":
                assert body["reply"].startswith("[concierge]")
            else:
                assert body["reply"].startswith("[friendly]")
                assert applied is False, f"standard customer got premium limit: {body}"
    check = (await client.get("/api/v1/consistency")).json()
    assert check["ok"], check


async def test_retried_request_is_applied_exactly_once(client) -> None:  # type: ignore[no-untyped-def]
    (cust,) = await create_customers(client, 1)
    payload = {"customer_id": cust["id"], "conversation_id": "retry-conv",
               "message": "add 20", "idempotency_key": "client-msg-001"}
    res = await asyncio.gather(*(client.post("/api/v1/chat", json=payload) for _ in range(10)))
    bodies = [r.json() for r in res]
    assert {b["request_id"] for b in bodies} == {bodies[0]["request_id"]}
    assert sum(1 for b in bodies if not b["replayed"]) == 1
    assert (await client.get(f"/api/v1/customers/{cust['id']}")).json()["credit_balance"] == 20
    msgs = (await client.get("/api/v1/conversations/retry-conv/messages",
                             params={"customer_id": cust["id"]})).json()
    assert len(msgs) == 2


async def test_retry_without_conversation_id_is_still_idempotent(client) -> None:  # type: ignore[no-untyped-def]
    (cust,) = await create_customers(client, 1)
    payload = {"customer_id": cust["id"], "message": "add 15", "idempotency_key": "k-xyz"}
    await asyncio.gather(*(client.post("/api/v1/chat", json=payload) for _ in range(6)))
    assert (await client.get(f"/api/v1/customers/{cust['id']}")).json()["credit_balance"] == 15
    assert (await client.get("/api/v1/consistency")).json()["ok"]


async def test_customer_cannot_use_another_customers_conversation(client) -> None:  # type: ignore[no-untyped-def]
    a, b = await create_customers(client, 2)
    r = await client.post("/api/v1/chat", json={"customer_id": a["id"], "message": "hi"})
    conv = r.json()["conversation_id"]
    r = await client.post("/api/v1/chat", json={"customer_id": b["id"], "conversation_id": conv,
                                                "message": "let me in"})
    assert r.status_code == 404
    r = await client.get(f"/api/v1/conversations/{conv}/messages", params={"customer_id": b["id"]})
    assert r.status_code == 404


async def test_pipeline_is_not_globally_serialised(client_factory) -> None:  # type: ignore[no-untyped-def]
    """50 conversations x 200 ms of 'model time' each. Fully serialised this
    would take >= 10 s. With per-conversation isolation it should take about
    one model call plus DB overhead."""
    async with client_factory(fake_llm_min_ms=200, fake_llm_max_ms=200) as c:
        customers = await create_customers(c, 50)
        start = time.perf_counter()
        reports = await run_many(c, customers, turns=1)
        elapsed = time.perf_counter() - start
    assert not [lk for r in reports for lk in r.leaks]
    assert elapsed < 3.0, f"took {elapsed:.2f}s - pipeline looks serialised"
