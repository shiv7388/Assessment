from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class CustomerCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    tier: Literal["standard", "premium"] = "standard"


class CustomerOut(BaseModel):
    id: str
    name: str
    tier: str
    marker: str
    credit_balance: int


class ChatRequest(BaseModel):
    customer_id: str = Field(min_length=1, max_length=64)
    conversation_id: str | None = Field(default=None, max_length=64)
    message: str = Field(min_length=1, max_length=2000)
    # Clients should send one per logical message and re-use it on retry.
    idempotency_key: str | None = Field(default=None, max_length=128)


class ToolCallOut(BaseModel):
    name: str
    ok: bool
    message: str
    data: dict = Field(default_factory=dict)


class ChatResponse(BaseModel):
    request_id: str
    conversation_id: str
    customer_id: str
    reply: str
    served_by: str
    mode: Literal["fixed", "legacy"]
    tool_calls: list[ToolCallOut] = Field(default_factory=list)
    replayed: bool = False


class MessageOut(BaseModel):
    seq: int
    role: str
    content: str
    request_id: str


class LLMSettingsOut(BaseModel):
    provider: Literal["fake", "openai"]
    active_provider: str  # what requests actually use right now
    base_url: str
    model: str
    has_key: bool
    key_preview: str  # e.g. "sk-…a1b2"; the full key is never returned
    key_file: str
    can_edit: bool


class LLMSettingsIn(BaseModel):
    provider: Literal["fake", "openai"]
    # Leave empty to keep the saved key. Never echoed back.
    api_key: str | None = Field(default=None, max_length=500)
    base_url: str | None = Field(default=None, max_length=300)
    model: str | None = Field(default=None, max_length=120)
    clear_key: bool = False


class LLMTestResult(BaseModel):
    ok: bool
    message: str
