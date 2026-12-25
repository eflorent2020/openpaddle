"""Error framework: one catalog maps every API error code to HTTP status + safe message.

Responses never contain stack traces, paths, library or model names (PROMPT §4/§5).
`details` may only carry sanitized, client-safe facts (e.g. page counts).
"""

from __future__ import annotations

from typing import Any

# code -> (http_status, default_message)  — PROMPT §5 error table.
ERROR_CATALOG: dict[str, tuple[int, str]] = {
    # alex-app.fr DESIGN.md §2: no detail on which check failed; WWW-Authenticate carries
    # the DPoP error. The reason stays in the server log.
    "INVALID_TOKEN": (401, "Invalid access token."),
    "INSUFFICIENT_SCOPE": (403, "Token lacks the scope or role required by this service."),
    "INVALID_BASE64": (400, "Invalid base64 content."),
    "INVALID_REQUEST": (422, "Invalid request."),
    "INVALID_OPTIONS": (422, "Invalid conversion options."),
    "UNSUPPORTED_LANGUAGE": (422, "Unsupported language."),
    "UNSUPPORTED_FORMAT": (415, "Unsupported file format."),
    "INVALID_FILE": (422, "Invalid or corrupted file."),
    "PDF_ENCRYPTED": (422, "PDF is encrypted."),
    "FILE_TOO_LARGE": (413, "File exceeds the size limit."),
    "DOCUMENT_TOO_MANY_PAGES": (413, "Document exceeds the page limit."),
    "RATE_LIMIT_EXCEEDED": (429, "Rate limit exceeded."),
    "USAGE_LIMIT_EXCEEDED": (402, "Monthly usage limit exceeded."),
    "SERVER_BUSY": (503, "Server is busy."),
    "OCR_TIMEOUT": (504, "Conversion timed out."),
    "CONVERSION_FAILED": (500, "Conversion failed."),
    "INTERNAL_ERROR": (500, "Internal server error."),
    # Framework-level errors (not in the PROMPT §5 table; documented extension, ARCH §9.4).
    "NOT_FOUND": (404, "Resource not found."),
    "METHOD_NOT_ALLOWED": (405, "Method not allowed."),
}


class AppError(Exception):
    """Raise anywhere in the app; handlers render the standard error envelope."""

    def __init__(
        self,
        code: str,
        message: str | None = None,
        details: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        if code not in ERROR_CATALOG:
            raise ValueError(f"unknown error code: {code!r}")
        self.code = code
        self.status_code, default_message = ERROR_CATALOG[code]
        self.message = message if message is not None else default_message
        self.details = details
        self.headers = headers
        super().__init__(self.message)
