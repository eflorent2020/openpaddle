"""Liveness/readiness (PROMPT §3.4): /healthz = process alive; /readyz = dependencies ready.

Readiness = database reachable and the OCR pool `ok` or `degraded` (a worker respawning;
others still serve). `loading` (initial model load) and `unhealthy` (crash loop / failed
load) are not ready. OCR_ENGINE=none reports `not_configured` (native-only server).
"""

from __future__ import annotations

from fastapi import APIRouter, Request
from sqlalchemy import text
from starlette.responses import JSONResponse

from app.core.config import Settings
from app.core.logging import get_logger
from app.documents.legacy_doc import soffice_available
from app.engines.paddle import languages
from app.schemas.capabilities import (
    CapabilitiesResponse,
    LanguageInfo,
    LimitsInfo,
    OcrFeatures,
)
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


@router.get(
    "/v1/capabilities",
    operation_id="getCapabilities",
    response_model=CapabilitiesResponse,
    tags=["meta"],
)
def get_capabilities(request: Request) -> CapabilitiesResponse:
    settings: Settings = request.app.state.settings
    ocr_available = settings.ocr_engine != "none"
    infos: list[LanguageInfo] = []
    for code in settings.ocr_languages if ocr_available else []:
        try:
            info = languages.model_info(code)
        except ValueError:
            continue
        infos.append(
            LanguageInfo(
                code=code,
                det_model=info["det"],
                rec_model=info["rec"],
                shared_group=info["shared"],
                note=info["note"],
            )
        )
    legacy_doc = settings.legacy_doc_enabled and soffice_available(settings.legacy_doc_soffice)
    return CapabilitiesResponse(
        formats=(
            ["docx"]
            + ["docm"]  # macros stripped, no external tool needed
            + (["doc", "odt"] if legacy_doc else [])
            + (["pdf", "image"] if ocr_available else ["pdf"])  # images are OCR-only inputs
        ),
        image_formats=["jpeg", "png", "bmp", "tiff", "webp"] if ocr_available else [],
        languages=infos,
        default_language=settings.ocr_default_language,
        limits=LimitsInfo(
            max_upload_size_mb=settings.max_upload_size_mb,
            max_pages_native=settings.max_pages_native,
            max_pages_ocr=settings.max_pages_ocr,
            convert_timeout_seconds=settings.convert_timeout_seconds,
        ),
        ocr=OcrFeatures(
            available=ocr_available,
            engine=settings.ocr_engine,
            device=settings.ocr_device,
            tables=settings.ocr_enable_tables,
            formula=settings.ocr_enable_formula,
            orientation=settings.ocr_enable_orientation,
            unwarping=settings.ocr_enable_unwarping,
        ),
    )
