"""App factory + lifespan (PROMPT §2/§11).

Lifespan owns process-wide resources: DB engine/session factory, the OCR worker pool
(started in a background thread so /readyz reports "loading" during model load) and the
ConversionService; the rate limiter lands in Phase 7. Uvicorn runs ONE worker (in-memory rate-limit
state correctness depends on it — PROMPT §7).

There is deliberately no module-level `app`: importing this module must not read `.env` or
reconfigure logging. Serve it with the factory flag:
    uvicorn app.main:create_app --factory --workers 1
"""

from __future__ import annotations

import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import anyio
from fastapi import FastAPI
from starlette.middleware.cors import CORSMiddleware

from app.api.errors import register_error_handlers
from app.api.middleware import RequestIDMiddleware
from app.api.routes import convert, me, meta, usage
from app.core.config import Settings, get_settings
from app.core.dpop import DpopAuthenticator
from app.core.logging import configure_logging, get_logger
from app.db.session import create_db_engine, create_session_factory
from app.engines.pool import OcrWorkerPool, PoolConfig
from app.services.conversion_service import ConversionService
from app.services.rate_limit import InMemoryRateLimiter

logger = get_logger(__name__)

# Response headers browsers may read cross-origin (the Angular client needs them, e.g. for
# `Accept: text/markdown` responses where usage only travels in headers — PROMPT §5).
CORS_EXPOSE_HEADERS = [
    "X-Request-ID",
    "X-Credits",
    "X-Pages-OCR",
    "X-Pages-Native",
    "X-Processing-Time-Ms",
    "Retry-After",
]


def create_app(settings: Settings | None = None) -> FastAPI:
    resolved = settings if settings is not None else get_settings()
    configure_logging(resolved)
    for warning in resolved.consistency_warnings():
        logger.warning("config_warning", extra={"detail": warning})

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.settings = resolved
        app.state.db_engine = create_db_engine(resolved)
        app.state.session_factory = create_session_factory(app.state.db_engine)
        pool: OcrWorkerPool | None = None
        if resolved.ocr_engine != "none":
            pool = OcrWorkerPool(PoolConfig.from_settings(resolved))
            threading.Thread(target=pool.start, name="ocr-pool-start", daemon=True).start()
        app.state.ocr_pool = pool
        app.state.conversion_service = ConversionService(pool, resolved)
        # In-memory fixed-window limiter: correct ONLY with uvicorn --workers 1
        # (PROMPT §7); behind the RateLimiter protocol so Redis can replace it.
        app.state.rate_limiter = (
            InMemoryRateLimiter(
                resolved.rate_limit_requests, float(resolved.rate_limit_window_seconds)
            )
            if resolved.rate_limit_enabled
            else None
        )
        logger.info(
            "startup_complete",
            extra={"app_env": resolved.app_env, "ocr_engine": resolved.ocr_engine},
        )
        try:
            yield
        finally:
            if pool is not None:
                await anyio.to_thread.run_sync(pool.close)
            app.state.db_engine.dispose()
            logger.info("shutdown_complete")

    app = FastAPI(
        title="Document-to-Markdown API",
        version="0.1.0",
        description="Convert DOCX, PDF and images to GitHub-Flavored Markdown. Auth: e-actes.app "
        "DPoP-bound ES256 access tokens (DESIGN.md §2) — headers `Authorization: DPoP <token>` "
        "and `DPoP: <proof>`, scope `ocr:convert`.",
        docs_url="/docs" if resolved.is_docs_enabled else None,
        redoc_url="/redoc" if resolved.is_docs_enabled else None,
        lifespan=lifespan,
    )
    app.add_middleware(RequestIDMiddleware)
    if resolved.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=resolved.cors_origins,
            allow_methods=["*"],
            allow_headers=["*"],
            expose_headers=CORS_EXPOSE_HEADERS,
        )
    app.state.settings = resolved  # also set before startup (tests, tooling)
    # Offline token verification (e-actes.app DESIGN.md §2); no fetch until first request.
    app.state.dpop_auth = DpopAuthenticator.from_settings(resolved)
    register_error_handlers(app)
    app.include_router(meta.router)
    app.include_router(me.router)
    app.include_router(convert.router)
    app.include_router(usage.router)
    return app
