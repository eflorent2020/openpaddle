"""Liveness/readiness (PROMPT §3.4): /healthz = process alive; /readyz = dependencies ready.

Readiness = database reachable and the OCR pool `ok` or `degraded` (a worker respawning;
others still serve). `loading` (initial model load) and `unhealthy` (crash loop / failed
load) are not ready. OCR_ENGINE=none reports `not_configured` (native-only server).
"""

from __future__ import annotations

from fastapi import APIRouter, Request
from sqlalchemy import text
from starlette.responses import JSONResponse

from app.core.logging import get_logger
from app.schemas.common import HealthResponse, ReadyResponse

logger = get_logger(__name__)

router = APIRouter(tags=["meta"])


@router.get("/healthz", response_model=HealthResponse, operation_id="healthz")
def healthz() -> HealthResponse:
    return HealthResponse()


@router.get("/readyz", response_model=ReadyResponse, operation_id="readyz")
def readyz(request: Request) -> JSONResponse:
    checks: dict[str, str] = {}

    engine = getattr(request.app.state, "db_engine", None)
    if engine is None:
        checks["database"] = "not_configured"
    else:
        try:
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            checks["database"] = "ok"
        except Exception:
            logger.warning("readiness_database_check_failed")
            checks["database"] = "error"

    pool = getattr(request.app.state, "ocr_pool", None)
    if pool is None:
        checks["ocr_pool"] = "not_configured"
    else:
        state = pool.state()  # loading | ok | degraded | unhealthy (ARCHITECTURE §6.2)
        checks["ocr_pool"] = state

    ready = checks["database"] == "ok" and checks["ocr_pool"] in {
        "ok",
        "degraded",
        "not_configured",
    }
    body = ReadyResponse(status="ready" if ready else "not_ready", checks=checks)
    return JSONResponse(status_code=200 if ready else 503, content=body.model_dump(mode="json"))
