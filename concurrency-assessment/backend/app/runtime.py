"""Process-wide runtime objects, created once in the app lifespan.

Everything here is either immutable or stateless-and-concurrency-safe.
Mutable state is never stored on these objects; it lives in the database.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.ai.llm import LLMRegistry
from app.config import Settings
from app.db.engine import Database
from app.db.schema import LEGACY_METADATA, STRICT_METADATA, init_schema
from app.legacy.service import LegacyChatService
from app.repositories import Repositories
from app.services.chat_service import ChatService
from app.services.leases import LeaseManager


@dataclass(frozen=True, slots=True)
class Runtime:
    settings: Settings
    db: Database
    repos: Repositories
    llm_registry: LLMRegistry
    chat: ChatService
    legacy: LegacyChatService | None

    @classmethod
    async def start(cls, settings: Settings) -> Runtime:
        db = Database(settings.db_path, settings.db_busy_timeout_ms)
        await init_schema(db, STRICT_METADATA)
        repos = Repositories.build(db)
        llm_registry = LLMRegistry(settings)
        leases = LeaseManager(db, settings.lease_ttl_s, settings.lease_wait_timeout_s)
        chat = ChatService(settings=settings, repos=repos, leases=leases, llm_registry=llm_registry)

        legacy = None
        if settings.enable_legacy:
            ldb = Database(settings.legacy_db_path, settings.db_busy_timeout_ms)
            await init_schema(ldb, LEGACY_METADATA)
            legacy = LegacyChatService(ldb, llm_registry)
        return cls(settings=settings, db=db, repos=repos, llm_registry=llm_registry, chat=chat, legacy=legacy)

    async def stop(self) -> None:
        await self.llm_registry.aclose()
        await self.db.dispose()
        if self.legacy is not None:
            await self.legacy.db.dispose()
