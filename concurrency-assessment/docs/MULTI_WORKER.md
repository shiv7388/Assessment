# Multi-worker / multi-process considerations

## What breaks when you add workers

| Mechanism | One process | Several processes |
|---|---|---|
| Module globals, singletons | Shared by all requests (race) | One copy per process, so they diverge |
| `asyncio.Lock` / `threading.Lock` | Excludes within the process | Excludes nothing across processes |
| `lru_cache` / in-memory caches | Stale after writes | Stale *and* different per process; cannot be invalidated |
| Agent memory in RAM | Leaks across conversations | The conversation's history depends on which process you hit |

That's why the fixed design keeps **no mutable state in process memory**. Every process is
interchangeable, so the load balancer needs **no sticky sessions**.

## How the fixed design stays correct across processes

* **Mutual exclusion per conversation** comes from a lease row in the shared database
  (`INSERT … ON CONFLICT DO UPDATE … WHERE expires_at < now`), not from an in-process lock.
* **Atomicity of balance updates** comes from single SQL statements inside `BEGIN IMMEDIATE`
  transactions, which SQLite serialises across processes.
* **Idempotency and uniqueness** come from database constraints, which hold whichever process writes.
* **Schema creation** runs inside `BEGIN IMMEDIATE`, so six processes starting together cannot race on
  `CREATE TABLE`.

Verified by `tests/multiprocess/test_multi_worker.py`: a real `uvicorn --workers 3` server,
40 customers × 3 turns, a credit storm on one customer and 20 parallel messages to one conversation,
spread across 3 processes, with 0 leaks, the exact expected balance (300), contiguous seq 1..40 and a clean
consistency report.

## SQLite-specific limits (and why they are acceptable here)

* **One host only.** SQLite is a file. Several containers can share it through a *local* Docker volume
  on one machine; it must not sit on a network file system (NFS/SMB), where file locking is unreliable.
  Scaling past one host means moving to Postgres. The repositories use SQLAlchemy Core and plain SQL, so
  that is mainly a URL change. On Postgres, `SELECT … FOR UPDATE SKIP LOCKED` or advisory locks could
  replace the lease table.
* **One writer at a time.** Throughput depends on keeping write transactions short. The design never holds
  a transaction across the LLM call, and every write transaction is a handful of indexed statements.
* **WAL files** (`app.db-wal`, `app.db-shm`) must live next to the database on the same volume.

## Lease details

* TTL (default 30 s) means a crashed worker can't leave a conversation stuck.
* Expiry uses wall-clock time. Containers on one host share a clock; across hosts you would need NTP or a
  DB-side clock.
* If an LLM call outlives the TTL, another request may take the lease. The optimistic version check then
  rejects the late commit with HTTP 409, so no turn is lost or interleaved. A production deployment with
  slow models should add lease renewal (heartbeat) or a longer TTL; see TRADEOFFS.md.

## Load balancer configuration (`deploy/nginx.conf`)

* Round-robin, no sticky sessions (none needed).
* `proxy_next_upstream error` only: Nginx retries a request only when it never reached an upstream. A chat
  POST that did reach one is never replayed blindly; clients retry with the same idempotency key, which the
  API deduplicates.
* `X-Request-ID` is generated at the edge and propagated, so one request can be traced through Nginx and
  the API logs.
