"""Chat orchestration (the production-safe pipeline).

Per request:
    1. Load the customer (immutable snapshot) and pick its frozen TierPolicy.
    2. Build an immutable RequestContext and bind it to this task.
    3. Idempotency: a retried request returns the stored response.
    4. Take the per-conversation lease (works across processes).
    5. Read the conversation snapshot (short read transaction).
    6. Build a fresh agent and run it. NO database transaction is open here;
       tools that change state use their own short atomic transactions.
    7. Commit the turn with an optimistic version check (short write txn).
    8. Release the lease.

What is shared between requests: settings (frozen), the LLM provider and
repositories (stateless), the database (owns all mutable state).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

import structlog
from sqlalchemy.exc import IntegrityError

from app.ai.agent import build_agent
from app.ai.llm import LLMRegistry
from app.api.schemas import ChatRequest, ChatResponse, ToolCallOut
from app.config import TIER_POLICIES, Settings, worker_id
from app.context import RequestContext, bind
from app.errors import NotFound
from app.repositories import Repositories
from app.services.leases import LeaseManager

log = structlog.get_logger()


@dataclass(frozen=True, slots=True)
class ChatService:
    settings: Settings
    repos: Repositories
    leases: LeaseManager
    llm_registry: LLMRegistry

    async def handle(self, req: ChatRequest, request_id: str) -> ChatResponse:
        customer = await self.repos.customers.get(req.customer_id)
        if customer is None:
            raise NotFound("customer not found")
        policy = TIER_POLICIES[customer.tier]
        conversation_id = req.conversation_id or uuid.uuid4().hex
        idem_key = req.idempotency_key or request_id

        cached = await self.repos.idempotency.get(customer.id, idem_key)
        if cached is not None:
            return ChatResponse(**{**cached, "replayed": True})

        ctx = RequestContext(
            request_id=request_id,
            customer_id=customer.id,
            conversation_id=conversation_id,
            idempotency_key=idem_key,
            tier=customer.tier,
            policy=policy,
            worker=worker_id(),
        )
        with bind(ctx):
            owner = f"{ctx.worker}:{request_id}"
            async with self.leases.hold(conversation_id, owner):
                # A duplicate of this request may have finished while we
                # waited for the lease.
                cached = await self.repos.idempotency.get(customer.id, idem_key)
                if cached is not None:
                    return ChatResponse(**{**cached, "replayed": True})

                snap = await self.repos.conversations.get_or_create(
                    conversation_id, customer.id, self.settings.history_window
                )
                # The provider is resolved once per request (key.env may change).
                agent = build_agent(ctx, customer, self.llm_registry.get(), self.repos)
                result = await agent.run(snap.messages, req.message)

                response = ChatResponse(
                    request_id=request_id,
                    conversation_id=conversation_id,
                    customer_id=customer.id,
                    reply=result.reply,
                    served_by=ctx.worker,
                    mode="fixed",
                    tool_calls=[
                        ToolCallOut(name=t.name, ok=t.ok, message=t.message, data=dict(t.data))
                        for t in result.tool_results
                    ],
                )
                try:
                    await self.repos.conversations.append_turn(
                        conversation_id=conversation_id,
                        customer_id=customer.id,
                        expected_version=snap.version,
                        user_message=req.message,
                        reply=result.reply,
                        request_id=request_id,
                        idempotency_key=idem_key,
                        response=response.model_dump(),
                    )
                except IntegrityError:
                    # Same idempotency key committed by a parallel duplicate
                    # (e.g. a retry without conversation_id). Our transaction
                    # rolled back as a whole; return the stored response.
                    cached = await self.repos.idempotency.get(customer.id, idem_key)
                    if cached is None:
                        raise
                    return ChatResponse(**{**cached, "replayed": True})
            log.info("chat.handled", tools=len(result.tool_results))
            return response
