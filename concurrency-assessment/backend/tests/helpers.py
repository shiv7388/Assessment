"""Shared helpers for concurrency tests (in-process and multi-process).

Leak detection: every customer gets a unique name and a unique CANARY marker.
A response is a leak if it contains ANY other customer's name or marker, or
does not contain its own marker.
"""

from __future__ import annotations

import asyncio
import secrets
from dataclasses import dataclass, field

import httpx


@dataclass
class SessionReport:
    customer_id: str
    conversation_id: str | None = None
    leaks: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    served_by: set[str] = field(default_factory=set)


def api(legacy: bool) -> str:
    return "/api/v1/legacy" if legacy else "/api/v1"


async def create_customers(
    client: httpx.AsyncClient, n: int, tier: str = "standard", legacy: bool = False
) -> list[dict]:
    async def one(i: int) -> dict:
        name = f"Cust{i}x{secrets.token_hex(3)}"
        r = await client.post(f"{api(legacy)}/customers", json={"name": name, "tier": tier})
        r.raise_for_status()
        return r.json()

    return list(await asyncio.gather(*(one(i) for i in range(n))))


def find_leaks(body: dict, me: dict, everyone: list[dict]) -> list[str]:
    text = body.get("reply", "") + " " + " ".join(t["message"] for t in body.get("tool_calls", []))
    leaks = []
    if me["marker"] not in text:
        leaks.append(f"{me['name']}: own marker missing -> {text[:120]!r}")
    for other in everyone:
        if other["id"] == me["id"]:
            continue
        if other["marker"] in text or other["name"] in text:
            leaks.append(f"{me['name']} saw {other['name']}'s data -> {text[:120]!r}")
    if body.get("customer_id") != me["id"]:
        leaks.append(f"{me['name']}: response for customer {body.get('customer_id')}")
    return leaks


async def run_session(
    client: httpx.AsyncClient,
    me: dict,
    everyone: list[dict],
    turns: int,
    legacy: bool = False,
    message: str = "hello from {name} turn {i}",
) -> SessionReport:
    """One customer having a multi-turn conversation."""
    rep = SessionReport(customer_id=me["id"])
    for i in range(turns):
        payload = {"customer_id": me["id"], "message": message.format(name=me["name"], i=i)}
        if rep.conversation_id:
            payload["conversation_id"] = rep.conversation_id
        r = await client.post(f"{api(legacy)}/chat", json=payload)
        if r.status_code != 200:
            rep.errors.append(f"{r.status_code}: {r.text[:200]}")
            continue
        body = r.json()
        rep.conversation_id = body["conversation_id"]
        rep.served_by.add(body["served_by"])
        rep.leaks.extend(find_leaks(body, me, everyone))
    return rep


async def run_many(
    client: httpx.AsyncClient, customers: list[dict], turns: int, legacy: bool = False
) -> list[SessionReport]:
    return list(
        await asyncio.gather(*(run_session(client, c, customers, turns, legacy) for c in customers))
    )
