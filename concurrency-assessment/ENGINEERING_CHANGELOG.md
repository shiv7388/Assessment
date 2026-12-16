# Engineering changelog

## 1.1.0 - AI model settings in key.env

### Added
- **AI Settings page** to choose the built-in fake model or OpenAI (any OpenAI-compatible API), enter the API
  key, model and base URL, test the connection and save.
- Settings are stored in **`backend/key.env`** (single owner of the LLM configuration) and read from there.
  Each worker process checks the file's modification time per request and rebuilds its provider when it
  changes, so a save applies to all workers and containers without a restart. Writes are atomic
  (temp file + rename), so a worker never reads a half-written file.
- `GET/PUT /api/v1/settings/llm` and `POST /api/v1/settings/llm/test`. The full key is never returned
  (`sk-…abcd` preview only). Saving and testing are allowed only from loopback unless
  `APP_ALLOW_REMOTE_SETTINGS=true` (set in Docker, where port 8080 is now bound to 127.0.0.1).
- Model errors (bad key, network, quota) return HTTP 502 with a readable message; the conversation lease is
  still released.
- `start.bat`: one-click local start on Windows (sets up dependencies on the first run).

### Changed
- The greeting (`[tone] Hi <name> (<reference>)`) is built by the agent from the request's own immutable
  context; the model writes only the answer body. Leak detection therefore works identically with the fake
  model and a real one.
- Worker ids no longer include the machine's host name (`worker-<pid>`, or `api1-<pid>` in Docker via
  `APP_INSTANCE_NAME`). The UI no longer shows "last answered by".
- Tier limits shown in the UI come from `/api/v1/config` instead of being hard-coded.
- Tests use a temporary key.env, so they never read or change your real key.
- 8 new tests (31 in total).


## 1.0.0 - Concurrency-safe execution and state ownership

### Summary
Customer conversations leaked into each other and customer state was updated inconsistently under
concurrent and multi-worker load. The root causes were shared mutable objects across requests, mutable
global configuration, per-process caches and locks, and the same business state duplicated across three
layers. This release isolates all request state, makes the database the single owner of business state,
and adds cross-process concurrency control, without serialising the AI pipeline behind a global lock.
Details: `docs/ROOT_CAUSE.md`.

### Fixed
- **Cross-conversation leaks (L1, L2, L3, L5)**: the singleton agent, shared memory list, shared bound tool
  and `threading.local` are replaced by a per-request `SupportAgent`, stateless tools that receive an immutable
  `ToolContext`, and a `ContextVar`-bound immutable `RequestContext`.
- **Order-dependent behaviour (L4)**: global `SETTINGS` mutation removed. `Settings` is a frozen
  pydantic-settings model; `TIER_POLICIES` is a read-only mapping of frozen dataclasses.
- **Stale and per-process state (L6)**: removed the `lru_cache` of mutable customer profiles; the DB is read
  per request.
- **Lost credit updates (L7, L8)**: the balance now has one owner (`CustomerRepository`) and changes only
  through one atomic relative `UPDATE` with the limit in its `WHERE`, recorded in a ledger in the same transaction.
  The fake "concurrency-safe" per-call lock is gone.
- **Duplicate message sequence numbers (L9)**: seq is computed inside a single `BEGIN IMMEDIATE` transaction,
  backed by `UNIQUE(conversation_id, seq)` and an optimistic `version` check.
- **Cross-tenant conversation access (A1)**: conversations are always scoped by `customer_id`.
- **Blocking I/O on the event loop (A2)**, **unbounded shared memory (A4)** and **check-then-act limits (A6)**.

### Added
- Per-conversation **lease** (`conversation_leases`) that works across worker processes and containers.
- **Idempotency keys** for chat requests, and a unique `op_key` for tool side effects.
- `assert_customer` guard in repositories: cross-customer writes raise `IsolationViolation`.
- `/api/v1/consistency`: invariant checks (duplicate seq, seq gaps, balance vs ledger, tier limits) for both
  the fixed and legacy databases.
- SQLite hardening: WAL, `busy_timeout`, `BEGIN IMMEDIATE` for writes, retry with jitter on lock errors,
  race-free schema creation.
- Structured logging with request, customer, conversation and worker ids; `X-Request-ID` and `X-Served-By` headers.
- Pluggable LLM: deterministic `FakeLLM` with random latency (default) or any OpenAI-compatible endpoint.
- **Tests** (23): unit tests of the isolation primitives; in-process concurrency tests with up to 60 parallel
  customers; legacy reproduction tests proving each bug is detectable; a multi-process test against a real
  3-worker server.
- **Locust** load test with built-in leak detection, a hot-conversation user class and an end-of-run
  consistency report.
- **React frontend**: Concurrency Lab (parallel customers with leak highlighting, latency, worker
  distribution), Chat, and live Consistency & Metrics for fixed and legacy side by side.
- **Deployment**: Docker Compose with Nginx load-balancing 3 API containers × 2 Gunicorn/Uvicorn workers over
  a shared SQLite volume; optional Locust service; GitHub Actions CI.

### Kept on purpose
- `app/legacy/service.py`: the reconstructed buggy baseline, exposed under `/api/v1/legacy/*` for
  side-by-side demonstration. Disable with `APP_ENABLE_LEGACY=false`.

### Verification
| Check | Legacy | Fixed |
|---|---|---|
| 30 customers × 3 turns in parallel (in-process) | 53–66 of 90 replies leaked | 0 leaks (60 customers × 4 turns × 3 rounds) |
| 30–40 parallel credits for one customer | balance ≠ ledger | exact balance, ledger matches |
| Premium request, then a standard customer asks for 300 | applied with premium tone | refused, correct tone |
| 15–25 parallel messages in one conversation | duplicate seq numbers | contiguous seq, pairs adjacent |
| Sequential credits across 3 worker processes | balances diverge per worker | n/a (DB-owned) |
| Multi-process: 3 workers, 40 customers + credit storm + hot conversation | n/a | 0 leaks, balance 300, seq 1..40, consistent |
| Locust, 60 users, 25 s, 3 workers | 269 / 1,834 replies leaked | 0 / 1,512 failures, consistent |
| 50 conversations × 200 ms model time | 1.1 s | 1.08 s (no global serialisation) |

### Known limitations / follow-ups
See `docs/ADDITIONAL_ISSUES.md` (F1–F7): lease heartbeat, cleanup jobs, authenticated customer identity,
outbox for irreversible side effects, Postgres for multi-host, Alembic, rate limiting.
