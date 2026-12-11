"""POST /v1/convert — both transports, both Accept modes (PROMPT §5, ARCHITECTURE §9.2).

Size limits are enforced on the raw ASGI body stream, before any parser sees it: a
Content-Length pre-check, then a byte counter wrapped around `receive` that aborts with
FILE_TOO_LARGE as soon as the total passes the limit — chunked uploads without a
Content-Length cannot spool an unbounded multipart body to disk. Base64 limit = decoded limit x 4/3 + slack; strict decoding;
`data:` URI prefixes are rejected (R7). No DB session is open during conversion.
"""

from __future__ import annotations

import base64
import binascii
import json
import math
import time
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

import anyio
from fastapi import APIRouter, Depends, Query, Request
from pydantic import ValidationError
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import PlainTextResponse
from starlette.types import Message

from app.api.dependencies import require_auth
from app.api.openapi_helpers import AUTH_ERRORS, error_responses
from app.core.config import Settings
from app.core.exceptions import AppError
from app.core.logging import get_logger
from app.documents.detect import detect_format
from app.documents.ingest import InputDocument
from app.schemas.convert import (
    AssetInfo,
    ConvertOptionsPublic,
    ConvertResponse,
    DocumentInfo,
    JsonConvertRequest,
    PageInfoSchema,
    UsageInfo,
    WarningInfo,
)
from app.services import usage_service
from app.services.api_key_service import AuthContext
from app.services.conversion_service import ConversionResult

logger = get_logger(__name__)

router = APIRouter(tags=["convert"])

_CHUNK = 64 * 1024
_MULTIPART_SLACK = 1024 * 1024  # boundaries + options field overhead
_B64_SLACK = 64 * 1024

_CONVERT_ERRORS = (
    *AUTH_ERRORS,
    "INVALID_BASE64",
    "INVALID_REQUEST",
    "INVALID_OPTIONS",
    "UNSUPPORTED_LANGUAGE",
    "UNSUPPORTED_FORMAT",
    "INVALID_FILE",
    "PDF_ENCRYPTED",
    "FILE_TOO_LARGE",
    "DOCUMENT_TOO_MANY_PAGES",
    "SERVER_BUSY",
    "OCR_TIMEOUT",
    "RATE_LIMIT_EXCEEDED",
    "USAGE_LIMIT_EXCEEDED",
    "CONVERSION_FAILED",
    "INTERNAL_ERROR",
)


def _sanitized_validation_errors(exc: ValidationError) -> list[dict[str, Any]]:
    return [
        {"loc": list(err.get("loc", [])), "msg": err.get("msg", ""), "type": err.get("type", "")}
        for err in exc.errors()
    ]


def _parse_options(raw: Any) -> ConvertOptionsPublic:
    if raw is None or raw == "":
        return ConvertOptionsPublic()
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise AppError("INVALID_OPTIONS", "options is not valid JSON.") from exc
    try:
        return ConvertOptionsPublic.model_validate(raw)
    except ValidationError as exc:
        raise AppError(
            "INVALID_OPTIONS",
            "Invalid conversion options.",
            details={"errors": _sanitized_validation_errors(exc)},
        ) from exc


_MAX_FILENAME = 255


def _basename(name: str | None) -> str | None:
    if not name:
        return None
    base = Path(name.replace("\\", "/")).name
    base = "".join(ch for ch in base if ch.isprintable())[:_MAX_FILENAME]
    return base or None


def _too_large(max_bytes: int) -> AppError:
    return AppError("FILE_TOO_LARGE", f"File exceeds the {max_bytes // (1024 * 1024)} MB limit.")


def _limited_request(request: Request, body_limit: int, max_bytes: int) -> Request:
    """Same request, but its body stream raises FILE_TOO_LARGE past `body_limit` bytes."""
    content_length = request.headers.get("content-length")
    if content_length and content_length.isdigit() and int(content_length) > body_limit:
        raise _too_large(max_bytes)
    receive = request.receive
    total = 0

    async def limited_receive() -> Message:
        nonlocal total
        message = await receive()
        if message["type"] == "http.request":
            total += len(message.get("body", b""))
            if total > body_limit:
                raise _too_large(max_bytes)
        return message

    return Request(request.scope, limited_receive)


async def _read_multipart(
    request: Request, max_bytes: int
) -> tuple[bytes, str | None, ConvertOptionsPublic]:
    limited = _limited_request(request, max_bytes + _MULTIPART_SLACK, max_bytes)
    try:
        form = await limited.form()
    except StarletteHTTPException as exc:  # malformed multipart: Starlette's 400
        raise AppError("INVALID_REQUEST", "Malformed multipart body.") from exc
    try:
        upload = form.get("file")
        if not isinstance(upload, UploadFile):
            raise AppError("INVALID_REQUEST", "multipart requires a binary 'file' field.")
        chunks: list[bytes] = []
        total = 0
        while chunk := await upload.read(_CHUNK):
            total += len(chunk)
            if total > max_bytes:
                raise _too_large(max_bytes)
            chunks.append(chunk)
        options_raw = form.get("options")
        if isinstance(options_raw, UploadFile):
            raise AppError("INVALID_REQUEST", "options must be a JSON string field.")
        options = _parse_options(options_raw)
        return b"".join(chunks), _basename(upload.filename), options
    finally:
        await form.close()


async def _read_json(
    request: Request, max_bytes: int
) -> tuple[bytes, str | None, ConvertOptionsPublic]:
    limited = _limited_request(request, math.ceil(max_bytes * 4 / 3) + _B64_SLACK, max_bytes)
    body = await limited.body()
    try:
        payload = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise AppError("INVALID_REQUEST", "Body is not valid JSON.") from exc
    try:
        parsed = JsonConvertRequest.model_validate(payload)
    except ValidationError as exc:
        raise AppError(
            "INVALID_REQUEST",
            "Invalid request body.",
            details={"errors": _sanitized_validation_errors(exc)},
        ) from exc
    content = parsed.file.content.strip()
    if content.lower().startswith("data:"):
        raise AppError(
            "INVALID_BASE64", "data: URI prefixes are not accepted; send raw base64 content."
        )
    try:
        data = base64.b64decode(content, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise AppError("INVALID_BASE64", "Invalid base64 content.") from exc
    if len(data) > max_bytes:
        raise _too_large(max_bytes)
    return data, _basename(parsed.file.filename), _parse_options(parsed.options)


def _accept_q(accept: str) -> dict[str, float]:
    """media range -> q (RFC 9110 §12.5.1); malformed q values count as 0."""
    out: dict[str, float] = {}
    for part in accept.split(","):
        fields = [f.strip() for f in part.split(";")]
        media = fields[0].lower()
        if not media:
            continue
        q = 1.0
        for param in fields[1:]:
            name, _, value = param.partition("=")
            if name.strip().lower() == "q":
                try:
                    q = max(0.0, min(1.0, float(value)))
                except ValueError:
                    q = 0.0
        out[media] = max(q, out.get(media, 0.0))
    return out


def _wants_markdown(request: Request, format_param: str | None) -> bool:
    """?format wins; else Markdown only when text/markdown is explicitly acceptable and
    preferred at least as much as JSON (wildcards count for JSON, the default)."""
    if format_param is not None:
        return format_param == "md"
    q = _accept_q(request.headers.get("accept", ""))
    markdown = q.get("text/markdown", 0.0)
    if markdown <= 0.0:
        return False
    json_q = max(q.get("application/json", 0.0), q.get("application/*", 0.0), q.get("*/*", 0.0))
    return markdown >= json_q


def _credits(result: ConversionResult, settings: Settings) -> int:
    return usage_service.compute_credits(result.native_pages, result.ocr_pages, settings)


def _input_format(data: bytes) -> str:
    try:
        return detect_format(data)
    except AppError:
        return "unknown"


def _record_success(
    request: Request, auth: AuthContext, data: bytes, result: ConversionResult
) -> None:
    """Short post-processing transaction; a recording failure must not lose the result."""
    settings: Settings = request.app.state.settings
    try:
        with request.app.state.session_factory() as session:
            usage_service.record(
                session,
                request_id=request.state.request_id,
                user_id=auth.user_id,
                api_key_id=auth.key_id,
                status="completed",
                input_format=result.format,
                bytes_in=len(data),
                page_count=result.page_count,
                native_pages=result.native_pages,
                ocr_pages=result.ocr_pages,
                credits=_credits(result, settings),
                language=result.language,
                processing_time_ms=result.processing_time_ms,
            )
    except Exception:
        logger.exception("usage_record_failed")


def _record_failure(
    request: Request, auth: AuthContext, data: bytes, error_code: str, started: float
) -> None:
    try:
        with request.app.state.session_factory() as session:
            usage_service.record(
                session,
                request_id=request.state.request_id,
                user_id=auth.user_id,
                api_key_id=auth.key_id,
                status="failed",
                error_code=error_code,
                input_format=_input_format(data),
                bytes_in=len(data),
                credits=0,  # failed conversions are never billed
                processing_time_ms=int((time.monotonic() - started) * 1000),
            )
    except Exception:
        logger.exception("usage_record_failed")


def _response_examples() -> dict[str, Any]:
    scanned = {
        "id": "conv_9f2c1e7a8b4d4f0e9a1b2c3d4e5f6a7b",
        "status": "completed",
        "created_at": "2026-12-11T08:00:00Z",
        "document": {"filename": "scan.pdf", "format": "pdf", "page_count": 1, "language": "fr"},
        "markdown": "# Rapport scanné\n\nTexte reconnu par OCR.\n",
        "pages": [
            {
                "page_number": 1,
                "method": "ocr",
                "width": 1654,
                "height": 2339,
                "mean_confidence": 0.97,
            }
        ],
        "assets": [],
        "warnings": [],
        "usage": {"native_pages": 0, "ocr_pages": 1, "credits": 1, "processing_time_ms": 16500},
    }
    hybrid = {
        **scanned,
        "document": {"filename": "hybrid.pdf", "format": "pdf", "page_count": 2, "language": "fr"},
        "markdown": "Page texte native.\n\n# Page scannée\n\nTexte OCR.\n",
        "pages": [
            {
                "page_number": 1,
                "method": "text",
                "width": 595,
                "height": 842,
                "mean_confidence": None,
            },
            {
                "page_number": 2,
                "method": "ocr",
                "width": 1654,
                "height": 2339,
                "mean_confidence": 0.97,
            },
        ],
        "usage": {"native_pages": 1, "ocr_pages": 1, "credits": 2, "processing_time_ms": 18200},
    }
    return {
        "scannedPdf": {"summary": "Scanned PDF (all OCR)", "value": scanned},
        "hybridPdf": {"summary": "Hybrid PDF (text + OCR pages)", "value": hybrid},
    }


@router.post(
    "/v1/convert",
    operation_id="convertDocument",
    response_model=ConvertResponse,
    responses={
        200: {
            "description": "Conversion completed. JSON envelope, or raw Markdown with "
            "Accept: text/markdown / ?format=md (usage in X-* headers).",
            "content": {
                "application/json": {"examples": _response_examples()},
                "text/markdown": {"schema": {"type": "string"}, "example": "# Titre\n\nTexte.\n"},
            },
        },
        **error_responses(*_CONVERT_ERRORS),
    },
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "multipart/form-data": {
                    "schema": {
                        "type": "object",
                        "required": ["file"],
                        "properties": {
                            "file": {"type": "string", "format": "binary"},
                            "options": {
                                "type": "string",
                                "description": "ConvertOptions as a JSON string",
                            },
                        },
                    },
                    "example": {"file": "(binary DOCX/PDF/image)", "options": '{"language": "fr"}'},
                },
                "application/json": {
                    "schema": {
                        "type": "object",
                        "required": ["file"],
                        "properties": {
                            "file": {
                                "type": "object",
                                "required": ["content"],
                                "properties": {
                                    "content": {"type": "string", "description": "strict base64"},
                                    "filename": {"type": "string"},
                                },
                            },
                            "options": {"type": "object", "additionalProperties": True},
                        },
                    },
                    "example": {
                        "file": {"content": "<base64 of report.docx>", "filename": "report.docx"},
                        "options": {"language": "fr", "images": "reference"},
                    },
                },
            },
        }
    },
)
async def convert_document(
    request: Request,
    format: Literal["json", "md"] | None = Query(
        default=None, description="Response body: 'md' = raw Markdown, 'json' = envelope."
    ),
    auth: AuthContext = Depends(require_auth),
) -> Any:
    settings: Settings = request.app.state.settings

    limiter = getattr(request.app.state, "rate_limiter", None)
    if limiter is not None:
        limiter.check(auth.key_id)  # every attempt counts, including later failures

    max_bytes = settings.max_upload_bytes
    content_type = request.headers.get("content-type", "").lower()
    if content_type.startswith("multipart/form-data"):
        data, filename, options = await _read_multipart(request, max_bytes)
    elif content_type.startswith("application/json"):
        data, filename, options = await _read_json(request, max_bytes)
    else:
        raise AppError("INVALID_REQUEST", "Use multipart/form-data or application/json.")

    def quota_check(native_pages: int, ocr_pages: int) -> None:
        """Quota pre-check from the classification estimate, BEFORE OCR (PROMPT §7)."""
        limit = auth.monthly_credit_limit
        if limit <= 0:
            return  # unlimited
        estimate = usage_service.compute_credits(native_pages, ocr_pages, settings)
        with request.app.state.session_factory() as session:
            used = usage_service.credits_this_month(session, auth.user_id)
        if used + estimate > limit:
            raise AppError(
                "USAGE_LIMIT_EXCEEDED",
                "Monthly credit limit would be exceeded.",
                details={"limit": limit, "used": used, "estimated": estimate},
            )

    service = request.app.state.conversion_service
    # no limiter here: the service takes a native slot only around CPU-bound native work,
    # never while waiting for or using an OCR worker (ARCHITECTURE §6.2)
    started = time.monotonic()
    try:
        result: ConversionResult = await anyio.to_thread.run_sync(
            partial(
                service.convert, InputDocument(data, filename), options.to_internal(), quota_check
            )
        )
    except AppError as exc:
        await anyio.to_thread.run_sync(
            partial(_record_failure, request, auth, data, exc.code, started)
        )
        raise
    except Exception:
        await anyio.to_thread.run_sync(
            partial(_record_failure, request, auth, data, "INTERNAL_ERROR", started)
        )
        raise
    await anyio.to_thread.run_sync(partial(_record_success, request, auth, data, result))
    credits = _credits(result, settings)

    if _wants_markdown(request, format):
        return PlainTextResponse(
            result.markdown,
            media_type="text/markdown",
            headers={
                "X-Credits": str(credits),
                "X-Pages-OCR": str(result.ocr_pages),
                "X-Pages-Native": str(result.native_pages),
                "X-Processing-Time-Ms": str(result.processing_time_ms),
            },
        )

    return ConvertResponse(
        id=f"conv_{uuid4().hex}",
        created_at=datetime.now(UTC),
        document=DocumentInfo(
            filename=result.filename,
            format=result.format,
            page_count=result.page_count,
            language=result.language,
        ),
        markdown=result.markdown,
        pages=[
            PageInfoSchema(
                page_number=p.page_number,
                method=p.method,
                width=p.width,
                height=p.height,
                mean_confidence=p.mean_confidence,
            )
            for p in result.pages
        ],
        assets=[
            AssetInfo(
                id=a.id,
                format=a.format,
                data=base64.b64encode(a.data).decode("ascii"),
                page_number=a.page_number,
            )
            for a in result.assets
        ],
        warnings=[
            WarningInfo(code=w.code, message=w.message, page_number=w.page_number)
            for w in result.warnings
        ],
        usage=UsageInfo(
            native_pages=result.native_pages,
            ocr_pages=result.ocr_pages,
            credits=credits,
            processing_time_ms=result.processing_time_ms,
        ),
    )
