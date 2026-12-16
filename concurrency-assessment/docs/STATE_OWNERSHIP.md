# State ownership

Every piece of state has exactly one owner. Only the owner writes it; everybody else reads a snapshot.

## Classification

| State | Kind | Owner (only writer) | Storage | Lifetime | Shared between requests? |
|---|---|---|---|---|---|
| `Settings` (DB path, timeouts, LLM fallbacks) | Immutable config | Process startup | Frozen pydantic model | Process | Yes, read-only |
| `TIER_POLICIES` (tone, credit limits) | Immutable config | Code | `MappingProxyType` of frozen dataclasses | Process | Yes, read-only |
| LLM settings (provider, key, model, base URL) | Mutable config | AI Settings page (`LLMRegistry.save`, atomic write) | `backend/key.env` | Durable | Via the file only: each process caches an immutable snapshot keyed by the file's mtime/size and rebuilds it when the file changes |
| LLM provider / HTTP client | Shared resource, stateless | `LLMRegistry` (built from key.env) | `Runtime.llm_registry` | Until key.env changes | Yes, safe for concurrent use; a request keeps the provider it started with |
| Repositories, `LeaseManager` | Shared resource, stateless | Runtime | `Runtime` (frozen dataclass) | Process | Yes, hold no per-request data |
| `RequestContext` (request id, customer, conversation, idempotency key, chosen policy) | Request state | The request | Frozen dataclass + `ContextVar` | One request | **No** |
| `SupportAgent` instance | Request state | The request | Local variable | One request | **No**, built per request |
| `ToolContext` | Request state | The request | Frozen dataclass | One request | **No** |
| Customer profile + credit balance | Business state | `CustomerRepository` | `customers` table | Durable | Via DB only |
| Credit history | Business state (audit) | `CustomerRepository.add_credit` | `credit_ledger` (UNIQUE `op_key`) | Durable | Via DB only |
| Conversation history ("agent memory") | Business state | `ConversationRepository` | `messages` (UNIQUE `conversation_id, seq`) | Durable | Via DB only |
| Conversation version | Concurrency control | `ConversationRepository.append_turn` | `conversations.version` | Durable | Via DB only |
| Conversation lease | Concurrency control | `LeaseManager` | `conversation_leases` (TTL) | Seconds | Via DB only |
| Idempotent responses | Reliability | `ConversationRepository.append_turn` | `idempotency_keys` | Durable | Via DB only |

## Duplicated state that was consolidated

| Information | Legacy copies (all written) | Now |
|---|---|---|
| Credit balance | (1) `agent.customer["credit_balance"]` (lru_cache dict), (2) `tool.balance_cache`, (3) `customers.credit_balance` | **One**: `customers.credit_balance`, changed only by an atomic relative UPDATE. The ledger is an append-only audit, and the consistency check asserts `balance == SUM(ledger)` |
| Conversation memory | (1) `agent.memory` (shared list), (2) `messages` table | **One**: `messages`. The prompt history is a read-only snapshot taken per request |
| "Current customer" | `agent.customer`, `tool.customer_id`, `threading.local` | **One**: the immutable `RequestContext`, passed explicitly; the ContextVar copy is only for logging and the `assert_customer` guard |
| Tier limits / tone | Global `SETTINGS` dict edited per request | **One**: frozen `TIER_POLICIES`; the request selects an entry |

## Rules enforced in code

1. **Repositories are the only writers** of business state. Tools and the agent call repository methods.
2. **Repositories return frozen snapshots** (`app/repositories/models.py`); there is no live object to mutate.
3. **Every customer write checks the request context** (`assert_customer`), so a cross-customer write
   raises `IsolationViolation` instead of silently corrupting data.
4. **No cache of mutable business state** in process memory, because it can't be invalidated across workers.
5. **Invariants are checked from the data itself** (`/api/v1/consistency`), so ownership mistakes become
   visible instead of silent.
