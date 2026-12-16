"""Immutable application configuration.

Everything in this module is loaded once per process and is never mutated
afterwards. Request-specific values (customer, tier policy chosen for this
request, conversation id...) live in ``app.context.RequestContext`` instead.

Rule of thumb enforced by this split:
    * configuration  -> frozen, shared, read-only, safe to share across tasks
    * request state  -> created per request, owned by that request only
    * business state -> owned by the database (see docs/STATE_OWNERSHIP.md)
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from types import MappingProxyType
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


@dataclass(frozen=True, slots=True)
class TierPolicy:
    """Per-tier business rules. Frozen: a request selects one, it never edits one."""

    tone: str
    max_single_credit: int
    max_balance: int


# Read-only view: ``TIER_POLICIES["standard"] = ...`` raises TypeError and
# TierPolicy instances are frozen dataclasses, so nothing can be mutated.
TIER_POLICIES: Mapping[str, TierPolicy] = MappingProxyType(
    {
        "standard": TierPolicy(tone="friendly", max_single_credit=50, max_balance=200),
        "premium": TierPolicy(tone="concierge", max_single_credit=500, max_balance=2000),
    }
)


class Settings(BaseSettings):
    """Environment-driven settings. ``frozen=True`` makes instances immutable."""

    model_config = SettingsConfigDict(
        env_prefix="APP_", env_file=".env", frozen=True, extra="ignore"
    )

    db_path: str = "data/app.db"
    legacy_db_path: str = "data/legacy.db"
    enable_legacy: bool = True

    # LLM settings normally come from key.env (written by the AI Settings
    # page). These env values are only the fallback when key.env is absent.
    key_env_path: str = "key.env"
    llm_provider: Literal["fake", "openai"] = "fake"
    llm_base_url: str = "https://api.openai.com/v1"
    llm_api_key: str = ""
    llm_model: str = "gpt-4o-mini"
    llm_timeout_s: float = 30.0
    # The settings page may only be saved from this computer (loopback)
    # unless this is true. Docker sets it, and binds the port to localhost.
    allow_remote_settings: bool = False

    # Fake LLM latency window; random latency is what exposes race conditions.
    fake_llm_min_ms: int = 20
    fake_llm_max_ms: int = 120

    # Per-conversation lease (cross-process lock).
    lease_ttl_s: float = 30.0
    lease_wait_timeout_s: float = 30.0

    db_busy_timeout_ms: int = 15000
    history_window: int = 20

    cors_origins: tuple[str, ...] = ("http://localhost:5173", "http://127.0.0.1:5173")
    log_level: str = "INFO"
    log_json: bool = False


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Caching is safe here because the cached object is immutable."""
    return Settings()


def worker_id() -> str:
    """Identifies the worker process that served a request, e.g. "worker-1234"
    or "api1-1234" in Docker. Used to show how load is spread across workers.

    Deliberately does not include the machine's host name (that would expose
    the computer's name to every client). Computed on each call because
    worker processes are started after import.
    """
    instance = os.getenv("APP_INSTANCE_NAME", "").strip()
    return f"{instance or 'worker'}-{os.getpid()}"
