"""Immutable value objects returned by repositories.

Repositories hand out frozen snapshots, never live mutable objects. Code that
wants to change state must go back through a repository method, which is the
single owner of the write.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Customer:
    id: str
    name: str
    tier: str
    marker: str
    credit_balance: int
    version: int


@dataclass(frozen=True, slots=True)
class Message:
    seq: int
    role: str
    content: str
    request_id: str


@dataclass(frozen=True, slots=True)
class ConversationSnapshot:
    id: str
    customer_id: str
    version: int
    messages: tuple[Message, ...]


@dataclass(frozen=True, slots=True)
class CreditResult:
    applied: bool
    balance: int
    reason: str = ""
    replayed: bool = False
