# Concurrency architecture

```
Browser (React)  ──►  Nginx :8080  (round-robin load balancer, serves the built frontend)
                         ├──► api1  gunicorn: 2 × uvicorn worker processes
                         ├──► api2  gunicorn: 2 × uvicorn worker processes
                         └──► api3  gunicorn: 2 × uvicorn worker processes
                                    │
                                    ▼
                     SQLite (WAL) on a shared Docker volume
                     customers · conversations · messages · credit_ledger
                     conversation_leases · idempotency_keys
```

## Request lifecycle (`app/services/chat_service.py`)

```
POST /api/v1/chat
 │ middleware: request_id → ContextVar + structlog
 │
 ├─ 1. load customer snapshot ............................ short read txn
 ├─ 2. policy = TIER_POLICIES[tier]   (frozen, selected, never edited)
 ├─ 3. idempotency lookup → stored response? return it ... short read txn
 ├─ 4. ctx = RequestContext(...)  (frozen)  → bind to this task
 ├─ 5. LEASE(conversation_id) ............................ short write txns (poll with backoff)
 │     ├─ re-check idempotency (a duplicate may have finished meanwhile)
 │     ├─ snapshot = conversation history + version ...... short read txn
 │     ├─ agent = build_agent(ctx, customer)   (new object)
 │     ├─ agent.run()  ── NO transaction open ──
 │     │    ├─ tools(ToolContext) → repository methods ... each its own atomic txn
 │     │    └─ LLM call (the slow part, 20 ms – seconds)
 │     └─ append_turn(expected_version) .................. one write txn:
 │           version check + 2 messages + idempotency record
 └─ 6. release lease
```

## Concurrency controls and what each one protects

| Mechanism | Protects against | Scope |
|---|---|---|
| Per-request objects + `ContextVar` | Cross-conversation leaks inside a process (L1, L2, L3, L5) | One request |
| Frozen config | Order-dependent behaviour from mutated globals (L4) | Process |
| Per-conversation **lease** in the DB | Two processes running the same conversation at once (out-of-order turns, interleaved history) | One conversation, all processes |
| **Optimistic version check** on `conversations` | Lost turn if a lease ever expired mid-request (e.g. a very slow LLM call) | One conversation |
| **Atomic relative UPDATE** with the limit in the WHERE clause | Lost updates and check-then-act races on balances (L7) | One customer row |
| **UNIQUE constraints** (`seq`, `op_key`, idempotency key) | Duplicates even if application logic is wrong | Database |
| **Idempotency keys** | Client or network retries running the pipeline twice | Customer + key |
| `BEGIN IMMEDIATE` + `busy_timeout` + retry | SQLite `database is locked` under write contention | Database |

## Why this isn't a global lock

* The only lock is the lease on **one conversation**. Different conversations (and so different customers)
  never wait for each other.
* No database transaction is held during the LLM call. SQLite allows one writer at a time, so holding a
  write transaction across a 2-second model call would serialise the whole system; the design never does that.
* Measured: 50 conversations with 200 ms of model time each finish in about **1.1 s** (fully serialised ≥ 10 s),
  the same as the unsafe legacy version (`test_pipeline_is_not_globally_serialised`).

## Code map

| Path | Responsibility |
|---|---|
| `app/config.py` | Frozen settings and tier policies |
| `app/context.py` | `RequestContext`, ContextVar binding, `assert_customer` guard |
| `app/db/engine.py` | SQLite engine, WAL, `BEGIN IMMEDIATE`, lock retry |
| `app/db/schema.py` | Strict schema (fixed) and legacy schema |
| `app/repositories/*` | Only writers of business state; frozen snapshots |
| `app/services/leases.py` | Cross-process per-conversation lease |
| `app/services/chat_service.py` | Orchestration (the flow above) |
| `app/ai/*` | LLM providers, stateless tools, per-request agent |
| `app/legacy/service.py` | Reconstructed buggy baseline (L1–L9) |
