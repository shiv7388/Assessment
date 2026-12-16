"""key.env-based LLM settings: storage, masking, reload across processes,
access control, and a full chat through a (mocked) OpenAI-compatible API."""

from __future__ import annotations

import json
from pathlib import Path

import httpx

from app.ai.llm import FakeLLM, LLMConfig, LLMRegistry, OpenAICompatibleLLM, read_key_env, write_key_env
from tests.conftest import make_settings, running_client
from tests.helpers import create_customers

SECRET = "sk-test-1234567890abcdefWXYZ"


def _mock_openai(reply: str = "Sure, happy to help.", status: int = 200) -> httpx.MockTransport:
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == f"Bearer {SECRET}"
        if request.url.path.endswith("/chat/completions"):
            seen.append(json.loads(request.content))
            if status != 200:
                return httpx.Response(status, json={"error": {"message": "Incorrect API key provided"}})
            return httpx.Response(200, json={"choices": [{"message": {"content": reply}}]})
        return httpx.Response(404)

    t = httpx.MockTransport(handler)
    t.seen = seen  # type: ignore[attr-defined]
    return t


def test_key_env_round_trip_handles_special_characters(tmp_path: Path) -> None:
    path = tmp_path / "key.env"
    cfg = LLMConfig(provider="openai", api_key='sk-"quoted"\\x', base_url="http://localhost:11434/v1", model="llama3")
    write_key_env(path, cfg)
    assert read_key_env(path, LLMConfig()) == cfg
    assert not list(tmp_path.glob(".key.env.*"))  # temp file cleaned up


def test_registry_reloads_when_another_process_saves(tmp_path: Path) -> None:
    """Two registries = two worker processes sharing one key.env."""
    settings = make_settings(tmp_path)
    worker_a, worker_b = LLMRegistry(settings), LLMRegistry(settings)
    assert isinstance(worker_a.get(), FakeLLM) and isinstance(worker_b.get(), FakeLLM)
    worker_a.save(LLMConfig(provider="openai", api_key=SECRET, model="gpt-4o-mini"))
    assert isinstance(worker_b.get(), OpenAICompatibleLLM)  # picked up without restart
    assert worker_b.config().model == "gpt-4o-mini"
    worker_b.save(LLMConfig(provider="fake"))
    assert isinstance(worker_a.get(), FakeLLM)


def test_openai_without_key_falls_back_to_fake(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    write_key_env(Path(settings.key_env_path), LLMConfig(provider="openai", api_key=""))
    assert isinstance(LLMRegistry(settings).get(), FakeLLM)


async def test_settings_api_saves_to_key_env_and_never_returns_the_key(tmp_path: Path) -> None:
    async with running_client(make_settings(tmp_path)) as c:
        r = (await c.get("/api/v1/settings/llm")).json()
        assert r["provider"] == "fake" and r["has_key"] is False and r["can_edit"] is True
        assert r["key_file"] == "key.env"

        r = await c.put("/api/v1/settings/llm", json={"provider": "openai", "api_key": SECRET,
                                                       "model": "gpt-4o-mini"})
        assert r.status_code == 200, r.text
        body = r.json()
        assert SECRET not in r.text and body["has_key"] and body["key_preview"] == "sk-…WXYZ"
        assert body["active_provider"] == "openai"
        assert f'OPENAI_API_KEY="{SECRET}"' in (tmp_path / "key.env").read_text()

        # Saving again with an empty key keeps the stored key.
        r = await c.put("/api/v1/settings/llm", json={"provider": "openai", "api_key": "", "model": "gpt-4.1-mini"})
        assert r.json()["has_key"] and f'OPENAI_API_KEY="{SECRET}"' in (tmp_path / "key.env").read_text()
        assert (await c.get("/api/v1/config")).json()["llm_model"] == "gpt-4.1-mini"

        r = await c.put("/api/v1/settings/llm", json={"provider": "fake", "clear_key": True})
        assert r.json()["has_key"] is False and SECRET not in (tmp_path / "key.env").read_text()


async def test_settings_validation(tmp_path: Path) -> None:
    async with running_client(make_settings(tmp_path)) as c:
        r = await c.put("/api/v1/settings/llm", json={"provider": "openai"})
        assert r.status_code == 422  # openai without a key
        r = await c.put("/api/v1/settings/llm", json={"provider": "openai", "api_key": SECRET, "base_url": "ftp://x"})
        assert r.status_code == 422
        r = await c.put("/api/v1/settings/llm", json={"provider": "openai", "api_key": "a\nb"})
        assert r.status_code == 422


async def test_settings_cannot_be_changed_from_another_computer(tmp_path: Path) -> None:
    from app.main import create_app

    app = create_app(make_settings(tmp_path))
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app, client=("192.168.1.50", 5000))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            assert (await c.get("/api/v1/settings/llm")).json()["can_edit"] is False
            r = await c.put("/api/v1/settings/llm", json={"provider": "openai", "api_key": SECRET})
            assert r.status_code == 403
    assert not (tmp_path / "key.env").exists()


async def test_chat_uses_openai_from_key_env_and_keeps_isolation(tmp_path: Path) -> None:
    mock = _mock_openai("Your balance looks healthy.")
    async with running_client(make_settings(tmp_path)) as c:
        c._transport.app.state.runtime.llm_registry._transport = mock  # type: ignore[attr-defined]
        await c.put("/api/v1/settings/llm", json={"provider": "openai", "api_key": SECRET})
        a, b = await create_customers(c, 2)
        r = await c.post("/api/v1/chat", json={"customer_id": a["id"], "message": "add 20 credit"})
        body = r.json()
        assert r.status_code == 200, r.text
        assert body["reply"] == f"[friendly] Hi {a['name']} ({a['marker']}). Your balance looks healthy."
        sent = mock.seen[-1]  # type: ignore[attr-defined]
        system = sent["messages"][0]["content"]
        assert a["name"] in system and b["name"] not in system
        assert "Added 20 credit" in system  # tool result passed to the model
        assert sent["messages"][-1] == {"role": "user", "content": "add 20 credit"}


async def test_model_errors_return_502_and_release_the_conversation(tmp_path: Path) -> None:
    async with running_client(make_settings(tmp_path)) as c:
        c._transport.app.state.runtime.llm_registry._transport = _mock_openai(status=401)  # type: ignore[attr-defined]
        await c.put("/api/v1/settings/llm", json={"provider": "openai", "api_key": SECRET})
        (a,) = await create_customers(c, 1)
        r = await c.post("/api/v1/chat", json={"customer_id": a["id"], "conversation_id": "c1", "message": "hi"})
        assert r.status_code == 502 and "Incorrect API key" in r.json()["detail"]
        test = (await c.post("/api/v1/settings/llm/test", json={"provider": "openai"})).json()
        assert test["ok"] is False and "401" in test["message"]
        # Lease was released: switching back to the fake model, the same conversation works.
        await c.put("/api/v1/settings/llm", json={"provider": "fake"})
        r = await c.post("/api/v1/chat", json={"customer_id": a["id"], "conversation_id": "c1", "message": "hi"})
        assert r.status_code == 200
