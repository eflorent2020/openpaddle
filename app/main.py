"""App factory + lifespan (PROMPT §2/§11).

Lifespan owns process-wide resources: DB engine/session factory now; the OCR worker pool
and rate limiter are wired in Phases 5-7. Uvicorn runs ONE worker (in-memory rate-limit
state correctness depends on it — PROMPT §7).

There is deliberately no module-level `app`: importing this module must not read `.env` or
reconfigure logging. Serve it with the factory flag:
    uvicorn app.main:create_app --factory --workers 1
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from starlette.middleware.cors import CORSMiddleware

from app.api.errors import register_error_handlers
from app.api.middleware import RequestIDMiddleware
from app.api.routes import meta
from app.core.config import Settings, get_settings
from app.core.logging import configure_logging, get_logger
from app.db.session import create_db_engine, create_session_factory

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
        app.state.ocr_pool = None  # Phase 5: OcrWorkerPool
        logger.info("startup_complete", extra={"app_env": resolved.app_env})
        try:
            yield
        finally:
            app.state.db_engine.dispose()
            logger.info("shutdown_complete")

    app = FastAPI(
        title="Document-to-Markdown API",
        version="0.1.0",
        description="Convert DOCX, PDF and images to GitHub-Flavored Markdown.",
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
    register_error_handlers(app)
    app.include_router(meta.router)
    return app
