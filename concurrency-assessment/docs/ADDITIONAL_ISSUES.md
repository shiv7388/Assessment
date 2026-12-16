# Additional issues discovered

Issues found during the analysis that go beyond the cross-conversation leak itself.

## Fixed in this change

| # | Issue | Risk | Resolution |
|---|---|---|---|
| A1 | **No ownership check on `conversation_id`**: any customer could post into, or read, another customer's conversation by sending its id | Cross-tenant data access (security) | Conversations are looked up by `(id, customer_id)`; a mismatch returns 404 (doesn't reveal existence). Test: `test_customer_cannot_use_another_customers_conversation` |
| A2 | **Blocking `sqlite3` call inside an async request** (`load_profile`) | Stalls the event loop, so every conversation on that worker freezes | All DB access is async (aiosqlite) |
| A3 | **Other customers' messages sent to the LLM provider** (shared memory list) | Privacy / data-processing breach, beyond the visible reply leak | Prompt history is built only from this conversation's rows |
| A4 | **Unbounded shared memory list** in the singleton agent | Memory grows forever (memory leak) | No in-memory history; DB query with a window (`APP_HISTORY_WINDOW`) |
| A5 | **No idempotency**: a retried request (client timeout, proxy retry) re-runs tools | Double credits | Idempotency keys + UNIQUE `op_key` on the ledger. Tests: `test_retried_request_is_applied_exactly_once`, `test_retry_without_conversation_id_is_still_idempotent` |
| A6 | **Check-then-act on balance limits** (limit checked, then written later) | Limits can be exceeded under concurrency | Limit enforced inside the UPDATE's WHERE clause |
| A7 | **No request correlation in logs** | Leaks impossible to trace to a request | `X-Request-ID` from Nginx → ContextVar → every structlog line, plus `X-Served-By` header |
| A8 | **Deferred SQLite transactions upgrading to writes** | `database is locked` errors that busy_timeout can't resolve | `BEGIN IMMEDIATE` for writes + bounded retry with jitter |
| A9 | **Schema creation racing at startup** with several workers | Startup crash (`table already exists`) | `create_all` runs in a `BEGIN IMMEDIATE` transaction |
| A10 | **Load balancer retrying non-idempotent POSTs** if misconfigured | Duplicate execution | `proxy_next_upstream error` only; the idempotency key covers client retries |
| A11 | **Machine host name exposed** in every response (`X-Served-By`, `served_by`, health) | Information disclosure | Worker id is now `worker-<pid>` or an explicit `APP_INSTANCE_NAME` |
| A12 | **Changing the API key needed a restart of every worker** (config read once at start-up) | Workers disagree until restarted | key.env is re-read when it changes, in every process |

## Not fixed (recommended follow-ups)

| # | Issue | Recommendation |
|---|---|---|
| F1 | Lease has no heartbeat. An LLM call longer than `APP_LEASE_TTL_S` lets another request take over (the version check then returns 409, so no corruption) | Renew the lease every TTL/3 while the agent runs, or size the TTL to the model's p99.9 latency |
| F2 | `idempotency_keys` and expired `conversation_leases` rows are never cleaned up | Periodic cleanup job (delete keys older than 24 h, expired leases) |
| F3 | Customer identity comes from the request body | Take `customer_id` from an authenticated token (JWT/session), never from client input |
| F4 | Tool side effects commit before the reply is stored | Acceptable thanks to idempotent retries. For irreversible external side effects (payments), use an outbox pattern |
| F5 | SQLite limits the deployment to one host | Postgres for multi-host; see MULTI_WORKER.md |
| F6 | Alembic migrations were planned; this build uses an idempotent `create_all` at startup | Add Alembic before the first schema change in production |
| F7 | No rate limiting per customer | Nginx `limit_req` keyed by customer, or an API-level limiter |
| F8 | The API key is stored in plain text in key.env (protected by file permissions and loopback-only edits) | For shared servers, use the OS key store or a secrets manager |
