# Trade-offs

| Decision | Benefit | Cost | Alternative considered |
|---|---|---|---|
| **Per-conversation lease** (DB row with TTL) | Turns of one conversation never overlap, across all processes; other conversations unaffected | 2 extra short write transactions per request; polling with backoff while waiting; wall-clock dependent | In-process `asyncio.Lock` per key: doesn't work across workers. Global lock: correct but serialises everything (ruled out by the brief) |
| **Optimistic versioning** on conversations, in addition to the lease | Safety net if a lease expires mid-request; zero cost when there's no conflict | The late request gets a 409 and the client must retry | Lease alone: a slow LLM call past the TTL could interleave turns |
| **Atomic relative UPDATE** for balances | No lost updates, no check-then-act race, no lock needed | Business rules must be expressible in SQL (`WHERE balance + amt <= max`) | Read-modify-write under a lock: more contention, still needs a cross-process lock |
| **No transaction during the LLM call** | SQLite's single writer is never blocked by model latency | Tool side effects commit before the reply is stored; if the reply fails to commit, the credit stays applied | Saga/outbox. Here idempotency makes the retry safe: the same key replays the credit (UNIQUE `op_key`) instead of applying it twice |
| **Agent built per request** | Perfect isolation, trivial reasoning | Small CPU/allocation cost per request (no I/O). Expensive pieces (HTTP client) are still shared | Object pool: more complexity and risk of state carried between borrowers |
| **History rebuilt from the DB per request** | One source of truth; works across workers | One extra read per request | In-memory memory: fast but wrong across workers |
| **SQLite** (as required) | Zero-ops, file-based, WAL gives concurrent reads | One host; one writer at a time; must not be on a network share | Postgres: horizontal scale and row-level locks. Migration path kept open (SQLAlchemy Core + plain SQL) |
| **Idempotency keys stored forever** | Retries are always safe | Table grows; needs a TTL cleanup job in production | Redis with expiry (adds infrastructure) |
| **Fake LLM by default** | Deterministic, free, reproducible races in tests and load tests | Not a real model | `APP_LLM_PROVIDER=openai` switches to any OpenAI-compatible endpoint |
| **Legacy code kept in the repo** | Bugs are demonstrable and measurable side by side | More code to read; disable with `APP_ENABLE_LEGACY=false` | Keep it only in git history |

## Measured cost of the fixes

Short Locust run (60 users, 25 s, 3 worker processes, fake LLM 20–120 ms, single machine):

| | Requests | Failures / leaks | Median latency | Consistency report |
|---|---|---|---|---|
| Legacy | 1,834 | 269 leaked replies (14.7%) | ~100 ms | balance/ledger mismatches |
| Fixed | 1,512 | 0 | ~220 ms | all invariants hold |

The extra ~100 ms of median latency comes from the lease round-trips and SQLite's single writer under
contention (including a deliberately hot conversation that every `HotConversationUser` hammers). It is the
price of correctness on SQLite. The main levers if it matters are: an in-process per-key `asyncio.Lock`
in front of the DB lease (fewer DB polls when contention is in the same process), longer poll intervals
for hot conversations, or Postgres.

Throughput is *not* reduced by a global lock: 50 parallel conversations with 200 ms model time finish in
~1.1 s in both versions.
