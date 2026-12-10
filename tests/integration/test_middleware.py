from __future__ import annotations

import logging

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import CORS_EXPOSE_HEADERS, create_app


def test_client_request_id_kept_only_as_trace_hint(app: FastAPI, client: TestClient) -> None:
    seen: dict[str, object] = {}

    @app.get("/_test/state")
    def route(request: Request) -> dict[str, str]:
        seen["request_id"] = request.state.request_id
        seen["client_request_id"] = request.state.client_request_id
        return {}

    response = client.get("/_test/state", headers={"X-Request-ID": "trace-123.ab_C"})
    assert seen["request_id"] == response.headers["X-Request-ID"]
    assert seen["client_request_id"] == "trace-123.ab_C"

    client.get("/_test/state", headers={"X-Request-ID": "bad id with spaces"})
    assert seen["client_request_id"] is None
    client.get("/_test/state", headers={"X-Request-ID": "x" * 65})
    assert seen["client_request_id"] is None


def test_unhandled_error_has_request_id_header_and_log(
    app: FastAPI, caplog: pytest.LogCaptureFixture
) -> None:
    @app.get("/_test/boom")
    def route() -> None:
        raise RuntimeError("internal details")

    with (
        TestClient(app, raise_server_exceptions=False) as client,
        caplog.at_level(logging.ERROR),
    ):
        response = client.get("/_test/boom")
    assert response.status_code == 500
    request_id = response.headers["X-Request-ID"]
    assert response.json()["error"] == {
        "code": "INTERNAL_ERROR",
        "message": "Internal server error.",
        "request_id": request_id,
        "details": None,
    }
    records = [r for r in caplog.records if r.getMessage() == "unhandled_error"]
    assert records and records[0].request_id == request_id  # type: ignore[attr-defined]


def test_cors_exposes_custom_headers(settings: Settings) -> None:
    cors = settings.model_copy(update={"cors_origins": ["http://localhost:4200"]})
    with TestClient(create_app(cors)) as client:
        response = client.get("/healthz", headers={"Origin": "http://localhost:4200"})
    assert response.headers["access-control-allow-origin"] == "http://localhost:4200"
    exposed = {
        h.strip().lower() for h in response.headers["access-control-expose-headers"].split(",")
    }
    assert {h.lower() for h in CORS_EXPOSE_HEADERS} <= exposed
    assert "x-request-id" in exposed
