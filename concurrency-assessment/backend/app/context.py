"""Request-scoped execution context.

``contextvars`` is the correct isolation primitive for asyncio: every task
gets its own copy of the context, so two conversations interleaving on the
same event-loop thread can never see each other's value. ``threading.local``
(used by the legacy code) is NOT safe here because all tasks share one thread.

The context is also passed explicitly into the agent and tools. The
ContextVar exists for cross-cutting concerns (logging, defensive checks in
repositories), not as a hidden global for business logic.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

import structlog

from app.config import TierPolicy


@dataclass(frozen=True, slots=True)
class RequestContext:
    request_id: str
    customer_id: str
    conversation_id: str
    idempotency_key: str
    tier: str
    policy: TierPolicy
    worker: str


class IsolationViolation(RuntimeError):
    """Raised when code tries to touch state of a customer other than the one
    the current request belongs to. Should never happen; if it does, it is a
    bug and we fail loudly instead of leaking data."""


_current: ContextVar[RequestContext | None] = ContextVar("request_context", default=None)


def current() -> RequestContext | None:
    return _current.get()


@contextmanager
def bind(ctx: RequestContext) -> Iterator[RequestContext]:
    token = _current.set(ctx)
    structlog.contextvars.bind_contextvars(
        customer_id=ctx.customer_id, conversation_id=ctx.conversation_id
    )
    try:
        yield ctx
    finally:
        structlog.contextvars.unbind_contextvars("customer_id", "conversation_id")
        _current.reset(token)


def assert_customer(customer_id: str) -> None:
    """Defence in depth used by repositories before every customer write."""
    ctx = _current.get()
    if ctx is not None and ctx.customer_id != customer_id:
        raise IsolationViolation(
            f"request for customer {ctx.customer_id} attempted to modify {customer_id}"
        )
