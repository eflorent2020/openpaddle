from __future__ import annotations

import json
import logging

from app.core.config import Settings
from app.core.logging import JsonFormatter, RequestIdFilter, configure_logging, request_id_ctx


def make_record(msg: str = "hello") -> logging.LogRecord:
    return logging.LogRecord(
        name="test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg=msg,
        args=(),
        exc_info=None,
    )


def test_json_formatter_fields() -> None:
    record = make_record("conversion done")
    record.request_id = "abc123"
    record.credits = 2  # structured extra
    payload = json.loads(JsonFormatter().format(record))
    assert payload["message"] == "conversion done"
    assert payload["level"] == "INFO"
    assert payload["logger"] == "test"
    assert payload["request_id"] == "abc123"
    assert payload["credits"] == 2
    assert "timestamp" in payload


def test_json_formatter_exception() -> None:
    try:
        raise RuntimeError("boom")
    except RuntimeError:
        import sys

        record = make_record()
        record.exc_info = sys.exc_info()
    payload = json.loads(JsonFormatter().format(record))
    assert "RuntimeError: boom" in payload["exception"]


def test_request_id_filter_uses_contextvar() -> None:
    token = request_id_ctx.set("ctx-id")
    try:
        record = make_record()
        assert RequestIdFilter().filter(record) is True
        assert record.request_id == "ctx-id"  # type: ignore[attr-defined]
    finally:
        request_id_ctx.reset(token)


def test_configure_logging_formats() -> None:
    configure_logging(Settings(_env_file=None, log_format="json", api_key_pepper="x"))
    root = logging.getLogger()
    assert isinstance(root.handlers[0].formatter, JsonFormatter)
    configure_logging(Settings(_env_file=None, log_format="text", api_key_pepper="x"))
    assert not isinstance(logging.getLogger().handlers[0].formatter, JsonFormatter)
