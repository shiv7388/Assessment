"""Stateless tools.

Each tool is a plain async function. Everything it needs about the current
request arrives in an immutable ``ToolContext`` argument; nothing is stored on
a shared object. Compare legacy/agent.py, where one shared tool instance kept
``self.customer_id`` and was re-bound by every request.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

from app.config import TierPolicy
from app.repositories import Repositories


@dataclass(frozen=True, slots=True)
class ToolContext:
    customer_id: str
    conversation_id: str
    request_id: str
    idempotency_key: str
    policy: TierPolicy


@dataclass(frozen=True, slots=True)
class ToolCall:
    name: str
    args: Mapping[str, int | str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ToolResult:
    name: str
    ok: bool
    message: str
    data: Mapping[str, int | str | bool] = field(default_factory=dict)


ToolFn = Callable[[ToolContext, Repositories, Mapping[str, int | str], int], Awaitable[ToolResult]]


async def get_balance(
    tctx: ToolContext, repos: Repositories, _args: Mapping[str, int | str], _idx: int
) -> ToolResult:
    bal = await repos.customers.get_balance(tctx.customer_id)
    return ToolResult("get_balance", True, f"Your credit balance is {bal}.", {"balance": bal})


async def add_credit(
    tctx: ToolContext, repos: Repositories, args: Mapping[str, int | str], idx: int
) -> ToolResult:
    amount = int(args.get("amount", 0))
    if amount <= 0:
        return ToolResult("add_credit", False, "Credit amount must be positive.")
    if amount > tctx.policy.max_single_credit:
        return ToolResult(
            "add_credit",
            False,
            f"I can't add {amount} credit; the limit per request is {tctx.policy.max_single_credit}.",
            {"amount": amount, "applied": False},
        )
    # op_key is derived from the idempotency key: a retried request re-uses
    # it, so the ledger's UNIQUE constraint stops a double credit.
    op_key = f"{tctx.customer_id}:{tctx.idempotency_key}:{idx}"
    res = await repos.customers.add_credit(
        tctx.customer_id, amount, op_key, tctx.request_id, tctx.policy.max_balance
    )
    if not res.applied:
        return ToolResult(
            "add_credit",
            False,
            f"I can't add {amount} credit: {res.reason}. Balance stays {res.balance}.",
            {"amount": amount, "applied": False, "balance": res.balance},
        )
    return ToolResult(
        "add_credit",
        True,
        f"Added {amount} credit. New balance is {res.balance}.",
        {"amount": amount, "applied": True, "balance": res.balance, "replayed": res.replayed},
    )


# Read-only registry shared by all requests.
TOOL_REGISTRY: Mapping[str, ToolFn] = MappingProxyType(
    {"get_balance": get_balance, "add_credit": add_credit}
)

_CREDIT_RE = re.compile(r"\b(?:add|give|refund|credit)\s+(\d+)", re.IGNORECASE)
_BALANCE_RE = re.compile(r"\b(balance|how much credit|credits? left)\b", re.IGNORECASE)


def route(message: str) -> tuple[ToolCall, ...]:
    """Tiny deterministic intent router (stands in for model tool-calling)."""
    calls: list[ToolCall] = []
    for m in _CREDIT_RE.finditer(message):
        calls.append(ToolCall("add_credit", MappingProxyType({"amount": int(m.group(1))})))
    if not calls and _BALANCE_RE.search(message):
        calls.append(ToolCall("get_balance"))
    return tuple(calls)
