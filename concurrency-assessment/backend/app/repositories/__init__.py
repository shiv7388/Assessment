from __future__ import annotations

from dataclasses import dataclass

from app.db.engine import Database
from app.repositories.conversations import ConversationRepository, IdempotencyRepository
from app.repositories.customers import CustomerRepository


@dataclass(frozen=True, slots=True)
class Repositories:
    """Stateless repositories; safe to share across concurrent requests."""

    customers: CustomerRepository
    conversations: ConversationRepository
    idempotency: IdempotencyRepository

    @classmethod
    def build(cls, db: Database) -> Repositories:
        return cls(
            customers=CustomerRepository(db),
            conversations=ConversationRepository(db),
            idempotency=IdempotencyRepository(db),
        )
