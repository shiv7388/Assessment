"""FastAPI application factory.

Run one process:      uvicorn app.main:app --reload
Run several workers:  gunicorn app.main:app -k uvicorn.workers.UvicornWorker -w 4 -b 0.0.0.0:8000
                      (or: uvicorn app.main:app --workers 4)
"""

from __future__ import annotations

import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

from app.api.routes import register_error_handlers, router
from app.config import Settings, get_settings, worker_id
from app.logging_setup import configure_logging
from app.runtime import Runtime

log = structlog.get_logger()


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        configure_logging(settings.log_level, settings.log_json)
        app.state.runtime = await Runtime.start(settings)
        log.info("worker.started", worker=worker_id(), llm=app.state.runtime.llm_registry.get().name)
        try:
            yield
        finally:
            await app.state.runtime.stop()

    app = FastAPI(title="Concurrency-safe Support Bot", version="1.0.0", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.cors_origins),
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Request-ID", "X-Served-By"],
    )

    @app.middleware("http")
    async def request_context(request: Request, call_next):  # type: ignore[no-untyped-def]
        request_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex
        request.state.request_id = request_id
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(request_id=request_id, worker=worker_id())
        started = time.perf_counter()
        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        response.headers["X-Served-By"] = worker_id()
        log.debug("http.request", path=request.url.path, status=response.status_code,
                  ms=round((time.perf_counter() - started) * 1000, 1))
        return response

    register_error_handlers(app)
    app.include_router(router)
    return app


app = create_app()
