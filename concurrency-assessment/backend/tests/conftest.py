from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest
import pytest_asyncio

from app.config import Settings
from app.legacy.service import reset_legacy_globals
from app.main import create_app


def make_settings(tmp_path: Path, **overrides) -> Settings:  # type: ignore[no-untyped-def]
    base = dict(
        db_path=str(tmp_path / "app.db"),
        legacy_db_path=str(tmp_path / "legacy.db"),
        # Never read or write the real backend/key.env from tests.
        key_env_path=str(tmp_path / "key.env"),
        llm_provider="fake",
        fake_llm_min_ms=5,
        fake_llm_max_ms=60,
        log_level="WARNING",
    )
    base.update(overrides)
    return Settings(**base)


@asynccontextmanager
async def running_client(settings: Settings) -> AsyncIterator[httpx.AsyncClient]:
    reset_legacy_globals()
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test", timeout=120) as c:
            yield c
    reset_legacy_globals()


@pytest_asyncio.fixture
async def client(tmp_path: Path) -> AsyncIterator[httpx.AsyncClient]:
    async with running_client(make_settings(tmp_path)) as c:
        yield c


@pytest.fixture
def client_factory(tmp_path: Path) -> Callable:
    """For tests that need non-default settings (e.g. fixed LLM latency)."""

    def _factory(**overrides):  # type: ignore[no-untyped-def]
        return running_client(make_settings(tmp_path, **overrides))

    return _factory
