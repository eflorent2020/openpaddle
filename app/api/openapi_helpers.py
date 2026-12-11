"""OpenAPI helper: declare error responses (model + examples) for every status code."""

from __future__ import annotations

from typing import Any

from app.api.errors import error_payload
from app.core.exceptions import ERROR_CATALOG
from app.schemas.common import ErrorResponse


def error_responses(*codes: str) -> dict[int | str, dict[str, Any]]:
    """Merge codes sharing a status into one response entry with per-code examples."""
    out: dict[int | str, dict[str, Any]] = {}
    for code in codes:
        status = ERROR_CATALOG[code][0]
        entry = out.setdefault(
            status,
            {"model": ErrorResponse, "content": {"application/json": {"examples": {}}}},
        )
        entry["content"]["application/json"]["examples"][code] = {
            "summary": code,
            "value": error_payload(code, "req_0123456789abcdef"),
        }
    return out


AUTH_ERRORS = (
    "API_KEY_MISSING",
    "API_KEY_INVALID",
    "API_KEY_EXPIRED",
    "API_KEY_REVOKED",
    "USER_INACTIVE",
)
