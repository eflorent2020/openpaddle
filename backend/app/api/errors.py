"""Exception handlers rendering the standard error envelope (PROMPT §5).

All errors: `{"error": {"code", "message", "request_id", "details?"}}` + `X-Request-ID`.
FastAPI/Pydantic validation errors map to INVALID_REQUEST; validation `input`/`ctx`
values are stripped (they can contain file content or secrets).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import JSONResponse, Response

from app.core.exceptions import ERROR_CATALOG, AppError
from app.core.logging import get_logger, request_id_ctx
from app.schemas.common import ErrorDetail, ErrorResponse

logger = get_logger(__name__)

_FRAMEWORK_CODES = {404: "NOT_FOUND", 405: "METHOD_NOT_ALLOWED"}


def _request_id(request: Request) -> str:
    return str(getattr(request.state, "request_id", request_id_ctx.get()))


def error_payload(
    code: str,
    request_id: str,
    message: str | None = None,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The standard error envelope as JSON-ready data (also used by the request-ID middleware)."""
    envelope = ErrorResponse(
        error=ErrorDetail(
            code=code,
            message=message if message is not None else ERROR_CATALOG[code][1],
            request_id=request_id,
            details=details,
        )
    )
    return envelope.model_dump(mode="json")


def error_response(
    request: Request,
    code: str,
    message: str | None = None,
    details: dict[str, Any] | None = None,
    status_code: int | None = None,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code if status_code is not None else ERROR_CATALOG[code][0],
        content=error_payload(code, _request_id(request), message, details),
        headers=headers,
    )


def register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def app_error_handler(request: Request, exc: AppError) -> Response:
        logger.info("app_error", extra={"error_code": exc.code, "http_status": exc.status_code})
        return error_response(
            request, exc.code, exc.message, exc.details, exc.status_code, exc.headers
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(request: Request, exc: RequestValidationError) -> Response:
        # Only loc/msg/type: never echo input values or ctx (may contain secrets/content).
        errors = [
            {
                "loc": list(err.get("loc", [])),
                "msg": err.get("msg", ""),
                "type": err.get("type", ""),
            }
            for err in exc.errors()
        ]
        return error_response(
            request, "INVALID_REQUEST", details={"errors": errors}, status_code=422
        )

    @app.exception_handler(StarletteHTTPException)
    async def http_error_handler(request: Request, exc: StarletteHTTPException) -> Response:
        # Framework-level errors (unknown route, wrong method, ...). 404/405 get their own
        # codes; any other 4xx keeps its HTTP status under INVALID_REQUEST, 5xx -> INTERNAL_ERROR
        # (ARCHITECTURE §9.4). Messages always come from the catalog, never from `exc.detail`.
        code = _FRAMEWORK_CODES.get(exc.status_code)
        if code is None:
            code = "INVALID_REQUEST" if exc.status_code < 500 else "INTERNAL_ERROR"
        return error_response(request, code, status_code=exc.status_code, headers=exc.headers)

    @app.exception_handler(Exception)
    async def unhandled_error_handler(request: Request, exc: Exception) -> Response:
        # Fallback only: RequestIDMiddleware normally turns unhandled exceptions into the
        # 500 envelope itself (with X-Request-ID). This catches errors raised outside it.
        logger.exception("unhandled_error", extra={"error_code": "INTERNAL_ERROR"})
        return error_response(request, "INTERNAL_ERROR", status_code=500)
