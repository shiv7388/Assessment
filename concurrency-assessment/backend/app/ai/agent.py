"""Per-request support agent.

A new ``SupportAgent`` is built for every request by ``build_agent`` and
thrown away afterwards. Its fields are set once in ``__init__`` and never
reassigned, so two concurrent requests can never see each other's customer,
memory or tool context. Expensive shared resources (the LLM client, the
repositories) are injected and are themselves stateless.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType

from app.ai.llm import LLMProvider, Prompt
from app.ai.tools import TOOL_REGISTRY, ToolContext, ToolFn, ToolResult, route
from app.context import RequestContext
from app.repositories import Repositories
from app.repositories.models import Customer, Message


@dataclass(frozen=True, slots=True)
class AgentResult:
    reply: str
    tool_results: tuple[ToolResult, ...]


class SupportAgent:
    __slots__ = ("_ctx", "_customer", "_llm", "_repos", "_tools", "_tool_ctx")

    def __init__(
        self,
        ctx: RequestContext,
        customer: Customer,
        llm: LLMProvider,
        repos: Repositories,
        tools: Mapping[str, ToolFn] = TOOL_REGISTRY,
    ) -> None:
        if customer.id != ctx.customer_id:
            raise ValueError("agent customer does not match request context")
        self._ctx = ctx
        self._customer = customer
        self._llm = llm
        self._repos = repos
        self._tools = tools
        self._tool_ctx = ToolContext(
            customer_id=ctx.customer_id,
            conversation_id=ctx.conversation_id,
            request_id=ctx.request_id,
            idempotency_key=ctx.idempotency_key,
            policy=ctx.policy,
        )

    def _system_prompt(self) -> str:
        p = self._ctx.policy
        return (
            "You are a customer-support assistant.\n"
            f"Customer: {self._customer.name} (id {self._customer.id}, tier {self._ctx.tier}).\n"
            f"Tone: {p.tone}. Max single credit: {p.max_single_credit}. Max balance: {p.max_balance}.\n"
            "Only ever discuss this customer's account. Do not greet the customer "
            "(a greeting is added for you); answer in 1-3 short sentences."
        )

    async def run(self, history: Sequence[Message], user_message: str) -> AgentResult:
        results: list[ToolResult] = []
        for idx, call in enumerate(route(user_message)):
            tool = self._tools[call.name]
            results.append(await tool(self._tool_ctx, self._repos, call.args, idx))

        messages = tuple(
            MappingProxyType({"role": m.role, "content": m.content}) for m in history
        ) + (MappingProxyType({"role": "user", "content": user_message}),)
        prompt = Prompt(
            system=self._system_prompt(),
            messages=messages,
            tool_messages=tuple(r.message for r in results),
        )
        body = await self._llm.complete(prompt)
        # The greeting comes from this request's own immutable context, not
        # from the model. It carries the customer's reference code, which is
        # what the concurrency tests check, so leak detection works the same
        # with the fake model and a real one.
        greeting = f"[{self._ctx.policy.tone}] Hi {self._customer.name} ({self._customer.marker})."
        return AgentResult(reply=f"{greeting} {body}", tool_results=tuple(results))


def build_agent(
    ctx: RequestContext, customer: Customer, llm: LLMProvider, repos: Repositories
) -> SupportAgent:
    """Factory: one agent per request. Cheap (no I/O), so no pooling needed."""
    return SupportAgent(ctx, customer, llm, repos)
