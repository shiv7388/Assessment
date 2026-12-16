"""Locust load test: many independent customers at once, through the load balancer.

Every simulated user is one customer with a unique CANARY marker. A response
that contains another customer's data (or misses its own marker) is reported
to Locust as a FAILURE named "LEAK", so leaks show up in the failure stats.

Run against the Docker stack (Nginx on :8080):
    locust -f locustfile.py --host http://localhost:8080
Headless, saving CSV results:
    locust -f locustfile.py --host http://localhost:8080 --headless -u 100 -r 20 -t 2m --csv results/fixed
Legacy baseline for comparison:
    MODE=legacy locust -f locustfile.py --host http://localhost:8080 --headless -u 100 -r 20 -t 2m --csv results/legacy

At the end of the run the consistency report (/consistency) is printed and
saved next to the CSV files.
"""

from __future__ import annotations

import json
import os
import random
import secrets
import threading
import uuid

from locust import FastHttpUser, between, events, task

MODE = os.getenv("MODE", "fixed")
API = "/api/v1/legacy" if MODE == "legacy" else "/api/v1"

# Registry of every customer created in this run, for cross-leak detection.
_known: dict[str, tuple[str, str]] = {}  # id -> (name, marker)
_known_lock = threading.Lock()
HOT_CONVERSATION = f"hot-{uuid.uuid4().hex[:8]}"


def _check_leak(resp, me_id: str, me_name: str, me_marker: str) -> str | None:  # type: ignore[no-untyped-def]
    try:
        body = resp.json()
    except Exception:
        return "invalid JSON"
    text = body.get("reply", "") + " " + " ".join(t.get("message", "") for t in body.get("tool_calls", []))
    if me_marker not in text:
        return f"own marker missing for {me_name}"
    with _known_lock:
        others = [(cid, n, m) for cid, (n, m) in _known.items() if cid != me_id]
    for _cid, name, marker in others:
        if marker in text or name in text:
            return f"{me_name} received {name}'s data"
    return None


class CustomerUser(FastHttpUser):
    """A customer chatting in their own conversation (the common case)."""

    weight = 8
    wait_time = between(0.2, 1.0)
    tier = "standard"

    def on_start(self) -> None:
        self.name = f"Load{secrets.token_hex(4)}"
        r = self.client.post(f"{API}/customers", json={"name": self.name, "tier": self.tier},
                             name="create customer")
        data = r.json()
        self.cid, self.marker = data["id"], data["marker"]
        with _known_lock:
            _known[self.cid] = (self.name, self.marker)
        self.conversation_id = uuid.uuid4().hex

    def _chat(self, message: str, conversation_id: str, label: str) -> None:
        payload = {"customer_id": self.cid, "conversation_id": conversation_id, "message": message,
                   "idempotency_key": uuid.uuid4().hex}
        with self.client.post(f"{API}/chat", json=payload, name=label, catch_response=True) as resp:
            if resp.status_code == 409:
                resp.success()  # lease busy: a correct, retryable answer under contention
                return
            if resp.status_code != 200:
                resp.failure(f"HTTP {resp.status_code}")
                return
            leak = _check_leak(resp, self.cid, self.name, self.marker)
            if leak:
                resp.failure(f"LEAK: {leak}")
            else:
                resp.success()

    @task(5)
    def small_talk(self) -> None:
        self._chat(f"hello from {self.name}", self.conversation_id, "chat")

    @task(2)
    def ask_balance(self) -> None:
        self._chat("what is my balance?", self.conversation_id, "chat: balance")

    @task(2)
    def add_credit(self) -> None:
        self._chat(f"please add {random.choice([5, 10, 20])} credit", self.conversation_id, "chat: credit")

    @task(1)
    def new_conversation(self) -> None:
        self.conversation_id = uuid.uuid4().hex
        self._chat(f"new chat from {self.name}", self.conversation_id, "chat: new conversation")


class PremiumUser(CustomerUser):
    weight = 2
    tier = "premium"

    @task(1)
    def big_credit(self) -> None:
        self._chat("add 300 credit", self.conversation_id, "chat: premium credit")


class HotConversationUser(CustomerUser):
    """Several users of ONE customer hammering the same conversation:
    exercises the per-conversation lease and optimistic versioning."""

    weight = 1
    _shared: dict = {}
    _shared_lock = threading.Lock()

    def on_start(self) -> None:
        with self._shared_lock:
            if not self._shared:
                super().on_start()
                self._shared.update(cid=self.cid, name=self.name, marker=self.marker)
            else:
                self.cid, self.name, self.marker = self._shared["cid"], self._shared["name"], self._shared["marker"]
        self.conversation_id = HOT_CONVERSATION

    @task
    def hammer(self) -> None:
        self._chat(f"hot message from {self.name}", HOT_CONVERSATION, "chat: hot conversation")


@events.test_stop.add_listener
def _report(environment, **_kw) -> None:  # type: ignore[no-untyped-def]
    host = environment.host or ""
    try:
        import urllib.request

        with urllib.request.urlopen(f"{host}{API}/consistency", timeout=30) as r:
            report = json.loads(r.read())
    except Exception as exc:  # pragma: no cover
        print(f"could not fetch consistency report: {exc}")
        return
    print(f"\n=== {MODE} consistency report ===\n{json.dumps(report, indent=2)}")
    prefix = environment.parsed_options.csv_prefix if environment.parsed_options else None
    if prefix:
        with open(f"{prefix}_consistency.json", "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2)
