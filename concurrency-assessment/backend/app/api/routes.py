from __future__ import annotations

from dataclasses import replace

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from app.ai.llm import LLMConfig, LLMError, OpenAICompatibleLLM, Prompt
from app.api.schemas import (
    ChatRequest,
    ChatResponse,
    CustomerCreate,
    CustomerOut,
    LLMSettingsIn,
    LLMSettingsOut,
    LLMTestResult,
    MessageOut,
)
from app.config import TIER_POLICIES, worker_id
from app.errors import ConversationBusy, NotFound, VersionConflict
from app.repositories.consistency import check_consistency
from app.runtime import Runtime

router = APIRouter(prefix="/api/v1")


def _rt(request: Request) -> Runtime:
    return request.app.state.runtime


def _legacy(request: Request):  # type: ignore[no-untyped-def]
    rt = _rt(request)
    if rt.legacy is None:
        raise HTTPException(404, "legacy mode is disabled (APP_ENABLE_LEGACY=false)")
    return rt.legacy


@router.get("/health")
async def health() -> dict:
    return {"status": "ok", "worker": worker_id()}


@router.get("/config")
async def public_config(request: Request) -> dict:
    rt = _rt(request)
    llm = rt.llm_registry.get()
    return {
        "llm_provider": llm.name,
        "llm_model": llm.model,
        "legacy_enabled": rt.legacy is not None,
        "tiers": {k: {"tone": p.tone, "max_single_credit": p.max_single_credit,
                      "max_balance": p.max_balance} for k, p in TIER_POLICIES.items()},
    }


# ---------------------------------------------------------------- fixed API --
@router.post("/customers", response_model=CustomerOut, status_code=201)
async def create_customer(body: CustomerCreate, request: Request) -> CustomerOut:
    c = await _rt(request).repos.customers.create(body.name, body.tier)
    return CustomerOut(id=c.id, name=c.name, tier=c.tier, marker=c.marker, credit_balance=c.credit_balance)


@router.get("/customers", response_model=list[CustomerOut])
async def list_customers(request: Request, limit: int = 100) -> list[CustomerOut]:
    cs = await _rt(request).repos.customers.list(min(limit, 500))
    return [CustomerOut(id=c.id, name=c.name, tier=c.tier, marker=c.marker, credit_balance=c.credit_balance)
            for c in cs]


@router.get("/customers/{customer_id}", response_model=CustomerOut)
async def get_customer(customer_id: str, request: Request) -> CustomerOut:
    c = await _rt(request).repos.customers.get(customer_id)
    if c is None:
        raise HTTPException(404, "customer not found")
    return CustomerOut(id=c.id, name=c.name, tier=c.tier, marker=c.marker, credit_balance=c.credit_balance)


@router.post("/chat", response_model=ChatResponse)
async def chat(body: ChatRequest, request: Request) -> ChatResponse:
    return await _rt(request).chat.handle(body, request.state.request_id)


@router.get("/conversations/{conversation_id}/messages", response_model=list[MessageOut])
async def conversation_messages(conversation_id: str, customer_id: str, request: Request) -> list[MessageOut]:
    snap = await _rt(request).repos.conversations.get(conversation_id, customer_id)
    if snap is None:
        raise HTTPException(404, "conversation not found")
    return [MessageOut(seq=m.seq, role=m.role, content=m.content, request_id=m.request_id) for m in snap.messages]


@router.get("/consistency")
async def consistency(request: Request) -> dict:
    return await check_consistency(_rt(request).db)


# ------------------------------------------------------------ LLM settings --
_LOOPBACK = {"127.0.0.1", "::1", "localhost"}


def _can_edit(request: Request) -> bool:
    host = request.client.host if request.client else ""
    return host in _LOOPBACK or _rt(request).settings.allow_remote_settings


def _settings_out(request: Request) -> LLMSettingsOut:
    reg = _rt(request).llm_registry
    cfg = reg.config()
    return LLMSettingsOut(
        provider=cfg.provider,
        active_provider=reg.get().name,
        base_url=cfg.base_url,
        model=cfg.model,
        has_key=bool(cfg.api_key),
        key_preview=cfg.key_preview,
        key_file=reg.path.name,
        can_edit=_can_edit(request),
    )


def _validated(request: Request, body: LLMSettingsIn) -> LLMConfig:
    reg = _rt(request).llm_registry
    cfg = reg.merged(
        provider=body.provider,
        base_url=(body.base_url or "").strip() or None,
        model=(body.model or "").strip() or None,
    )
    if body.clear_key:
        cfg = replace(cfg, api_key="")
    elif body.api_key and body.api_key.strip():
        cfg = replace(cfg, api_key=body.api_key.strip())
    if not cfg.base_url.startswith(("http://", "https://")):
        raise HTTPException(422, "Base URL must start with http:// or https://")
    if cfg.provider == "openai" and not cfg.api_key:
        raise HTTPException(422, "Enter an API key to use OpenAI, or choose the built-in fake model.")
    return cfg


@router.get("/settings/llm", response_model=LLMSettingsOut)
async def get_llm_settings(request: Request) -> LLMSettingsOut:
    return _settings_out(request)


@router.put("/settings/llm", response_model=LLMSettingsOut)
async def save_llm_settings(body: LLMSettingsIn, request: Request) -> LLMSettingsOut:
    if not _can_edit(request):
        raise HTTPException(403, "Settings can only be changed from the computer running the app.")
    cfg = _validated(request, body)
    try:
        _rt(request).llm_registry.save(cfg)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return _settings_out(request)


@router.post("/settings/llm/test", response_model=LLMTestResult)
async def test_llm_settings(body: LLMSettingsIn, request: Request) -> LLMTestResult:
    """Tests the values in the form (saved or not) with one tiny request."""
    if not _can_edit(request):
        raise HTTPException(403, "Settings can only be tested from the computer running the app.")
    cfg = _validated(request, body)
    if cfg.provider == "fake":
        return LLMTestResult(ok=True, message="The built-in fake model needs no key.")
    reg = _rt(request).llm_registry
    llm = reg.build(cfg)
    assert isinstance(llm, OpenAICompatibleLLM)
    try:
        reply = await llm.complete(Prompt(system="Reply with the single word OK.",
                                          messages=({"role": "user", "content": "ping"},)))
        return LLMTestResult(ok=True, message=f"Connected to {cfg.model}. The model replied: {reply[:60]}")
    except LLMError as exc:
        return LLMTestResult(ok=False, message=str(exc))
    finally:
        await llm.aclose()


# --------------------------------------------------------------- legacy API --
@router.post("/legacy/customers", response_model=CustomerOut, status_code=201)
async def legacy_create_customer(body: CustomerCreate, request: Request) -> CustomerOut:
    return CustomerOut(**await _legacy(request).create_customer(body.name, body.tier))


@router.post("/legacy/chat", response_model=ChatResponse)
async def legacy_chat(body: ChatRequest, request: Request) -> ChatResponse:
    return await _legacy(request).handle(body, request.state.request_id)


@router.get("/legacy/consistency")
async def legacy_consistency(request: Request) -> dict:
    return await check_consistency(_legacy(request).db)


# ----------------------------------------------------------- error mapping --
def register_error_handlers(app) -> None:  # type: ignore[no-untyped-def]
    @app.exception_handler(NotFound)
    async def _nf(_req, exc):  # type: ignore[no-untyped-def]
        return JSONResponse({"detail": str(exc) or "not found"}, status_code=404)

    @app.exception_handler(ConversationBusy)
    async def _busy(_req, exc):  # type: ignore[no-untyped-def]
        return JSONResponse({"detail": "conversation is busy, retry"}, status_code=409,
                            headers={"Retry-After": "1"})

    @app.exception_handler(LLMError)
    async def _llm(_req, exc):  # type: ignore[no-untyped-def]
        return JSONResponse({"detail": f"AI model error: {exc}"}, status_code=502)

    @app.exception_handler(VersionConflict)
    async def _vc(_req, exc):  # type: ignore[no-untyped-def]
        return JSONResponse({"detail": str(exc)}, status_code=409, headers={"Retry-After": "1"})
