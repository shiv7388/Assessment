"""Multi-process test: a real uvicorn server with several worker processes
sharing one SQLite file - the same topology as the Docker Compose stack
(Nginx -> several API processes -> shared database).

In-process locks, caches and globals cannot help here, so this is what proves
the per-conversation lease and the DB-owned state work across processes.

Skip with:  SKIP_MULTIPROCESS=1 pytest
"""

from __future__ import annotations

import asyncio
import os
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

from tests.helpers import create_customers, run_many

pytestmark = [
    pytest.mark.multiprocess,
    pytest.mark.skipif(os.getenv("SKIP_MULTIPROCESS") == "1", reason="SKIP_MULTIPROCESS=1"),
]

WORKERS = 3
BACKEND_DIR = Path(__file__).resolve().parents[2]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture
def server(tmp_path: Path) -> Iterator[str]:
    port = _free_port()
    env = {
        **os.environ,
        "APP_DB_PATH": str(tmp_path / "mp.db"),
        "APP_LEGACY_DB_PATH": str(tmp_path / "mp_legacy.db"),
        "APP_KEY_ENV_PATH": str(tmp_path / "key.env"),
        "APP_LLM_PROVIDER": "fake",
        "APP_FAKE_LLM_MIN_MS": "10",
        "APP_FAKE_LLM_MAX_MS": "80",
        "APP_LOG_LEVEL": "WARNING",
    }
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
         "--port", str(port), "--workers", str(WORKERS), "--log-level", "warning"],
        cwd=BACKEND_DIR, env=env,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        deadline = time.time() + 30
        while time.time() < deadline:
            try:
                if httpx.get(f"{base}/api/v1/health", timeout=1).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(0.2)
        else:
            raise RuntimeError("server did not start")
        time.sleep(1.0)  # let every worker finish startup
        yield base
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()


def _client(base: str) -> httpx.AsyncClient:
    # No keep-alive: every request opens a new connection, so the OS spreads
    # requests across worker processes (like round-robin at a load balancer).
    return httpx.AsyncClient(
        base_url=base, timeout=120,
        limits=httpx.Limits(max_connections=200, max_keepalive_connections=0),
    )


async def test_fixed_service_is_consistent_across_worker_processes(server: str) -> None:
    async with _client(server) as c:
        customers = await create_customers(c, 40)
        reports = await run_many(c, customers, turns=3)
        leaks = [lk for r in reports for lk in r.leaks]
        errors = [e for r in reports for e in r.errors]
        assert not errors, errors[:3]
        assert not leaks, leaks[:5]

        # Hot spots: one customer crediting from many conversations, and one
        # conversation receiving many parallel messages, across processes.
        (hot,) = await create_customers(c, 1, tier="premium")
        await asyncio.gather(*(
            c.post("/api/v1/chat", json={"customer_id": hot["id"], "message": f"add 10 ({i})"})
            for i in range(30)
        ))
        codes = await asyncio.gather(*(
            c.post("/api/v1/chat", json={"customer_id": hot["id"], "conversation_id": "mp-hot",
                                         "message": f"m{i}"})
            for i in range(20)
        ))
        assert [r.status_code for r in codes] == [200] * 20
        served = {r.json()["served_by"] for r in codes} | {w for r in reports for w in r.served_by}

        balance = (await c.get(f"/api/v1/customers/{hot['id']}")).json()["credit_balance"]
        msgs = (await c.get("/api/v1/conversations/mp-hot/messages",
                            params={"customer_id": hot["id"]})).json()
        check = (await c.get("/api/v1/consistency")).json()

    print(f"\nrequests served by {len(served)} worker processes: {sorted(served)}")
    assert balance == 300
    assert [m["seq"] for m in msgs] == list(range(1, 41))
    assert check["ok"], check
    assert len(served) >= 2, "load was not spread across processes; test is not meaningful"


async def test_legacy_cache_diverges_across_worker_processes(server: str) -> None:
    """Even WITHOUT concurrency, legacy credit updates go wrong across workers:
    each process has its own lru_cache copy of the balance (bug L6/L7)."""
    async with _client(server) as c:
        (cust,) = await create_customers(c, 1, legacy=True)
        order: list[str] = []
        for i in range(24):  # sequential on purpose
            r = await c.post("/api/v1/legacy/chat", json={"customer_id": cust["id"], "message": f"add 5 ({i})"})
            order.append(r.json()["served_by"])
        check = (await c.get("/api/v1/legacy/consistency")).json()
    # Divergence needs a worker to serve again after a different worker wrote.
    revisited = any(order[i] in order[:i] and order[i] != order[i - 1] for i in range(1, len(order)))
    if not revisited:
        pytest.skip(f"requests did not alternate between workers ({order}); cannot show divergence")
    print(f"\nlegacy cross-worker check: {check['violations']}")
    assert check["violations"]["balance_ledger_mismatch"] > 0, check
