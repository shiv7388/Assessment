# Root-cause analysis

## Context

The assessment describes a conversational AI service that looks correct under sequential testing but
behaves inconsistently under concurrent traffic. No source code came with the brief, so
`backend/app/legacy/service.py` reconstructs a service with exactly the reported symptoms. Every
bug is tagged (L1–L9) and reproduced by an automated test in
`backend/tests/concurrency/test_legacy_reproduction.py` and `backend/tests/multiprocess/test_multi_worker.py`.

## Execution model (the facts the bugs violate)

| Layer | What actually happens |
|---|---|
| One worker process | One OS thread runs one asyncio event loop. Many requests are in flight at once; they take turns at every `await` (DB call, LLM call, sleep). |
| Several workers | Uvicorn/Gunicorn starts N separate processes. Nothing in memory is shared between them: globals, caches and locks each exist N times. |
| Several containers | Nginx spreads requests round-robin over 3 containers × 2 processes. Two messages of the same conversation can land on different processes. |

Two consequences drive almost every bug:

1. **Any object shared by requests and modified per request is a race**, even with one thread, because
   another request runs at every `await`. "It's single-threaded, so it's safe" is false for asyncio.
2. **Anything kept in process memory is per process**, so it can't provide mutual exclusion or a
   single source of truth once there is more than one worker.

## Findings

| ID | Where | Defect | Symptom in the brief | Evidence (test) | Fix |
|---|---|---|---|---|---|
| L1 | `LegacySupportAgent.customer` | One agent instance for all requests; `run()` writes `self.customer`, awaits, then reads it back | Behaviour meant for one conversation shows up in another | `test_legacy_leaks_data_between_concurrent_customers`: 53–66 of 90 replies addressed to the wrong customer | New `SupportAgent` per request; fields set once in `__init__`, `__slots__`, no reassignment (`app/ai/agent.py`) |
| L2 | `LegacySupportAgent.memory` | One memory list shared by every conversation | Replies quote other customers' messages; prompts send other customers' data to the LLM | Same test: `You said: "hello from Cust24…"` in Cust0's reply | Memory rebuilt from the DB per request, only for this conversation (`ConversationRepository.get`) |
| L3 | `LegacyCreditTool.customer_id` | Shared tool re-bound with `bind(customer_id)` per request | Credit applied to the wrong account | Balance/ledger mismatch in legacy consistency report | Stateless tool functions receiving an immutable `ToolContext` (`app/ai/tools.py`) |
| L4 | `SETTINGS` dict | Global config mutated for premium customers and never restored | Standard customers get premium limits and tone; behaviour depends on request order, so it's hard to reproduce | `test_legacy_leaks_premium_policy_to_standard_customers` | Frozen `Settings` + read-only `TIER_POLICIES`; the request *selects* a policy, never edits one (`app/config.py`) |
| L5 | `threading.local` | Comment says "thread-safe request storage"; under asyncio every request shares the thread | Balance lookups read another customer's id | Leaks in the same test | `contextvars.ContextVar` (copied per task) + explicit parameters (`app/context.py`) |
| L6 | `@lru_cache load_profile` | Caches a **mutable** dict that callers modify; per process; sync I/O on the event loop | State correct in isolated tests but unreliable under load and across workers | `test_legacy_cache_diverges_across_worker_processes`: one worker reports a balance of 10 after another had reached 40, even with *sequential* requests | No cache of mutable business state; DB is the source of truth. `lru_cache` kept only for the immutable `Settings` |
| L7 | balance in agent memory + tool cache + DB | Same value in 3 places; update is read-modify-write with an absolute `SET balance = :new` | Inconsistent updates to customer state, lost credits | `test_legacy_loses_concurrent_credit_updates` (ledger ≠ balance); Locust legacy run | One owner (`CustomerRepository`); atomic relative `UPDATE … SET balance = balance + :amt WHERE … + :amt <= :max`, ledger row in the same transaction |
| L8 | `async with asyncio.Lock():` | "Concurrency-safe" lock created per call, so it excludes nobody. Even a shared one would be per process | Comment gives false confidence | Lost updates still happen with the lock in place | Per-conversation lease in the DB (cross-process) + atomic SQL for balances (`app/services/leases.py`) |
| L9 | message persistence | `seq = COUNT(*) + 1` read and written in separate transactions, no unique constraint | Duplicate or overwritten turns in a conversation | `test_legacy_duplicates_message_sequence_numbers` | Seq computed inside one `BEGIN IMMEDIATE` transaction + `UNIQUE(conversation_id, seq)` + optimistic version check |

## Why the failures were hard to reproduce, and why logging changed them

* The bugs only show when two requests interleave inside the window between "write shared state" and
  "read it back". Sequential tests never open that window (`test_legacy_looks_correct_when_tested_sequentially`
  passes).
* The window's width is set by I/O latency. Adding logging (I/O, or `await` on an async logger) or a
  debugger changes timing, which moves or closes the window. That makes it a classic heisenbug.
* Some bugs (L4, L6) depend on **which** requests ran earlier on **the same process**, so the outcome
  depends on load-balancer routing.

## Validation approach

The brief says not to trust comments. Each "thread-safe" or "concurrency-safe" claim in the legacy code
(L1, L3, L5, L8) was checked against the actual execution model and disproved by a test, not by reading.
The same scenarios run against the fixed service in `tests/concurrency/test_fixed_concurrency.py` and
`tests/multiprocess/test_multi_worker.py`, and all of them pass there.
