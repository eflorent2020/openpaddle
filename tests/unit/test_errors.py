from __future__ import annotations

import pytest

from app.core.exceptions import ERROR_CATALOG, AppError

# PROMPT §5 error table — the contract.
EXPECTED_STATUSES = {
    "API_KEY_MISSING": 401,
    "API_KEY_INVALID": 401,
    "API_KEY_EXPIRED": 401,
    "API_KEY_REVOKED": 401,
    "USER_INACTIVE": 403,
    "REGISTRATION_DISABLED": 403,
    "EMAIL_ALREADY_REGISTERED": 409,
    "LAST_ACTIVE_KEY": 409,
    "KEY_NOT_FOUND": 404,
    "INVALID_BASE64": 400,
    "INVALID_REQUEST": 422,
    "INVALID_OPTIONS": 422,
    "UNSUPPORTED_LANGUAGE": 422,
    "UNSUPPORTED_FORMAT": 415,
    "INVALID_FILE": 422,
    "PDF_ENCRYPTED": 422,
    "FILE_TOO_LARGE": 413,
    "DOCUMENT_TOO_MANY_PAGES": 413,
    "RATE_LIMIT_EXCEEDED": 429,
    "USAGE_LIMIT_EXCEEDED": 402,
    "SERVER_BUSY": 503,
    "OCR_TIMEOUT": 504,
    "CONVERSION_FAILED": 500,
    "INTERNAL_ERROR": 500,
    # documented framework-level extension (ARCHITECTURE §9.4)
    "NOT_FOUND": 404,
    "METHOD_NOT_ALLOWED": 405,
}


def test_catalog_matches_prompt_contract() -> None:
    assert {code: status for code, (status, _) in ERROR_CATALOG.items()} == EXPECTED_STATUSES


def test_every_code_has_a_safe_message() -> None:
    for code, (_, message) in ERROR_CATALOG.items():
        assert message, code
        assert message.endswith("."), code


def test_app_error_properties() -> None:
    err = AppError("SERVER_BUSY", details={"queue": 8}, headers={"Retry-After": "5"})
    assert err.status_code == 503
    assert err.message == "Server is busy."
    assert err.headers == {"Retry-After": "5"}
    custom = AppError("FILE_TOO_LARGE", "Too big.", details={"limit_mb": 25})
    assert custom.message == "Too big."
    assert custom.details == {"limit_mb": 25}


def test_unknown_code_rejected() -> None:
    with pytest.raises(ValueError, match="unknown error code"):
        AppError("NOT_A_CODE")
