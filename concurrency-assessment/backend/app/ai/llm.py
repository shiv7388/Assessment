"""LLM providers and their configuration (key.env).

Where LLM settings live
-----------------------
The model settings (provider, base URL, model, API key) are stored in one
file, ``key.env`` (path: ``APP_KEY_ENV_PATH``, default ``backend/key.env``).
The file is the single owner of this configuration. It is written by the
Settings page (``PUT /api/v1/settings/llm``) and read by every worker
process.

How workers pick up a change
----------------------------
Each process keeps an ``LLMRegistry``. On every request ``get()`` does an
``os.stat`` of key.env; if the file changed, it re-reads it and builds a new,
immutable provider. That works across worker processes and containers
without any messaging, because they all look at the same file. ``get()`` has
no ``await`` in it, so within one process it cannot interleave with another
request. A request keeps the provider object it got for its whole run, even
if the key changes meanwhile.

Providers hold no per-request state. FakeLLM is stateless apart from its RNG;
OpenAICompatibleLLM shares one httpx.AsyncClient, which is safe for
concurrent use.
"""

from __future__ import annotations

import asyncio
import os
import random
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Literal, Protocol

import httpx
from dotenv import dotenv_values

from app.config import Settings

DEFAULT_BASE_URL = "https://api.openai.com/v1"
DEFAULT_MODEL = "gpt-4o-mini"


class LLMError(Exception):
    """The model provider failed (bad key, network, quota...)."""


# ------------------------------------------------------------------ prompt --
@dataclass(frozen=True, slots=True)
class Prompt:
    system: str
    messages: tuple[Mapping[str, str], ...]
    tool_messages: tuple[str, ...] = ()
    # Extra structured data only the FakeLLM uses.
    facts: Mapping[str, str] = field(default_factory=dict)


class LLMProvider(Protocol):
    name: str
    model: str

    async def complete(self, prompt: Prompt) -> str: ...

    async def aclose(self) -> None: ...


# --------------------------------------------------------------- providers --
class FakeLLM:
    """Deterministic stand-in with random latency (exposes race conditions)."""

    name = "fake"
    model = "fake"

    def __init__(self, min_ms: int = 20, max_ms: int = 120) -> None:
        self._min = min_ms / 1000
        self._max = max_ms / 1000

    async def complete(self, prompt: Prompt) -> str:
        await asyncio.sleep(random.uniform(self._min, self._max))
        if prompt.tool_messages:
            return " ".join(prompt.tool_messages)
        last = prompt.messages[-1]["content"] if prompt.messages else ""
        turn = sum(1 for m in prompt.messages if m["role"] == "user")
        return f'You said: "{last}" (turn {turn}).'

    async def aclose(self) -> None:
        return None


class OpenAICompatibleLLM:
    """Any OpenAI-compatible /chat/completions endpoint (OpenAI, Azure-compatible
    gateways, Groq, Ollama, LM Studio...)."""

    name = "openai"

    def __init__(
        self, cfg: LLMConfig, timeout_s: float = 30.0, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self.model = cfg.model
        self._client = httpx.AsyncClient(
            base_url=cfg.base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {cfg.api_key}"},
            timeout=timeout_s,
            transport=transport,
        )

    async def complete(self, prompt: Prompt) -> str:
        system = prompt.system
        if prompt.tool_messages:
            system += (
                "\nThe following actions were already performed for the customer. "
                "Report their results accurately:\n" + "\n".join(prompt.tool_messages)
            )
        payload = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, *[dict(m) for m in prompt.messages]],
            "temperature": 0.3,
        }
        try:
            resp = await self._client.post("/chat/completions", json=payload)
        except httpx.HTTPError as exc:
            raise LLMError(f"Could not reach the model provider: {exc}") from exc
        if resp.status_code != 200:
            raise LLMError(f"The model provider returned HTTP {resp.status_code}: {_error_text(resp)}")
        try:
            return str(resp.json()["choices"][0]["message"]["content"]).strip()
        except (KeyError, IndexError, ValueError) as exc:
            raise LLMError("Unexpected response from the model provider") from exc

    async def list_models(self) -> list[str]:
        """Cheap call used by 'Test connection'."""
        try:
            resp = await self._client.get("/models")
        except httpx.HTTPError as exc:
            raise LLMError(f"Could not reach the model provider: {exc}") from exc
        if resp.status_code != 200:
            raise LLMError(f"The model provider returned HTTP {resp.status_code}: {_error_text(resp)}")
        data = resp.json().get("data", [])
        return [str(m.get("id")) for m in data if isinstance(m, dict)]

    async def aclose(self) -> None:
        await self._client.aclose()


def _error_text(resp: httpx.Response) -> str:
    try:
        err = resp.json().get("error", {})
        msg = err.get("message") if isinstance(err, dict) else str(err)
        return str(msg or resp.text)[:200]
    except ValueError:
        return resp.text[:200]


# ------------------------------------------------------------- key.env I/O --
Provider = Literal["fake", "openai"]


@dataclass(frozen=True, slots=True)
class LLMConfig:
    provider: Provider = "fake"
    api_key: str = ""
    base_url: str = DEFAULT_BASE_URL
    model: str = DEFAULT_MODEL

    @property
    def key_preview(self) -> str:
        if not self.api_key:
            return ""
        return f"{self.api_key[:3]}…{self.api_key[-4:]}" if len(self.api_key) > 10 else "••••"


_KEYS = {
    "provider": "LLM_PROVIDER",
    "api_key": "OPENAI_API_KEY",
    "base_url": "OPENAI_BASE_URL",
    "model": "OPENAI_MODEL",
}


def config_from_settings(settings: Settings) -> LLMConfig:
    """Fallback used when key.env does not exist (e.g. env vars in Docker)."""
    return LLMConfig(
        provider=settings.llm_provider,
        api_key=settings.llm_api_key,
        base_url=settings.llm_base_url or DEFAULT_BASE_URL,
        model=settings.llm_model or DEFAULT_MODEL,
    )


def read_key_env(path: Path, fallback: LLMConfig) -> LLMConfig:
    if not path.exists():
        return fallback
    raw = {k: (v or "") for k, v in dotenv_values(path).items()}
    provider = raw.get(_KEYS["provider"], "").strip().lower() or fallback.provider
    if provider not in ("fake", "openai"):
        provider = "fake"
    return LLMConfig(
        provider=provider,  # type: ignore[arg-type]
        api_key=raw.get(_KEYS["api_key"], fallback.api_key).strip(),
        base_url=raw.get(_KEYS["base_url"], "").strip() or fallback.base_url,
        model=raw.get(_KEYS["model"], "").strip() or fallback.model,
    )


def _quote(value: str) -> str:
    if any(c in value for c in "\r\n\0"):
        raise ValueError("values cannot contain line breaks")
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def write_key_env(path: Path, cfg: LLMConfig) -> None:
    """Atomic write: readers in other processes see the old or the new file,
    never a half-written one."""
    body = (
        "# LLM settings, written by the app's AI Settings page.\n"
        "# Keep this file private: it contains your API key. It is git-ignored.\n"
        f"{_KEYS['provider']}={_quote(cfg.provider)}\n"
        f"{_KEYS['api_key']}={_quote(cfg.api_key)}\n"
        f"{_KEYS['base_url']}={_quote(cfg.base_url)}\n"
        f"{_KEYS['model']}={_quote(cfg.model)}\n"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".key.env.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(body)
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


# ---------------------------------------------------------------- registry --
class LLMRegistry:
    """Per-process cache of the provider built from key.env."""

    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._settings = settings
        self.path = Path(settings.key_env_path)
        self._fallback = config_from_settings(settings)
        self._transport = transport  # tests inject a mock transport
        self._stamp: tuple[int, int] | None = None
        self._config = self._fallback
        self._provider: LLMProvider | None = None
        self._retired: list[LLMProvider] = []

    def _file_stamp(self) -> tuple[int, int]:
        try:
            st = self.path.stat()
            return (st.st_mtime_ns, st.st_size)
        except FileNotFoundError:
            return (0, 0)

    def config(self) -> LLMConfig:
        self._refresh()
        return self._config

    def get(self) -> LLMProvider:
        self._refresh()
        assert self._provider is not None
        return self._provider

    def _refresh(self) -> None:
        stamp = self._file_stamp()
        if stamp == self._stamp and self._provider is not None:
            return
        cfg = read_key_env(self.path, self._fallback)
        if self._provider is not None:
            # Requests in flight may still use it; close it at shutdown.
            self._retired.append(self._provider)
        self._provider = self.build(cfg)
        self._config = cfg
        self._stamp = stamp

    def build(self, cfg: LLMConfig) -> LLMProvider:
        if cfg.provider == "openai" and cfg.api_key:
            return OpenAICompatibleLLM(cfg, self._settings.llm_timeout_s, self._transport)
        return FakeLLM(self._settings.fake_llm_min_ms, self._settings.fake_llm_max_ms)

    def save(self, cfg: LLMConfig) -> LLMConfig:
        write_key_env(self.path, cfg)
        self._refresh()
        return self._config

    def merged(self, **changes: str | None) -> LLMConfig:
        """Current config with the given non-None fields replaced."""
        return replace(self.config(), **{k: v for k, v in changes.items() if v is not None})

    async def aclose(self) -> None:
        for p in [*self._retired, *([self._provider] if self._provider else [])]:
            await p.aclose()
