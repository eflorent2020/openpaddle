"""Usage recording, quota (402), rate limiting (429) through the API (Phase 7 gate)."""

from __future__ import annotations

import base64
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app
from tests.fixtures.docx_builders import build_runs
from tests.fixtures.pdf_builders import build_pdf_scanned


def convert_json(client: TestClient, headers: dict[str, str], data: bytes, name: str) -> Any:
    return client.post(
        "/v1/convert",
        headers=headers,
        json={"file": {"content": base64.b64encode(data).decode(), "filename": name}},
    )


def make_client(settings: Settings, **overrides: Any) -> TestClient:
    app = create_app(settings.model_copy(update=overrides))
    client = TestClient(app)
    client.__enter__()
    from app.db import models  # noqa: F401
    from app.db.base import Base

    Base.metadata.create_all(app.state.db_engine)
    return client


def register(client: TestClient, email: str = "usage@example.com") -> dict[str, str]:
    body = client.post("/v1/users", json={"email": email}).json()
    return {"Authorization": f"Bearer {body['api_key']['key']}"}


def test_success_recorded(client: TestClient, auth_headers: dict[str, str]) -> None:
    response = convert_json(client, auth_headers, build_runs(), "runs.docx")
    assert response.status_code == 200
    usage = client.get("/v1/usage", headers=auth_headers).json()
    assert usage["totals"]["requests"] == 1
    assert usage["totals"]["completed"] == 1
    assert usage["totals"]["credits"] == response.json()["usage"]["credits"]
    recent = usage["recent_requests"]["items"][0]
    assert recent["request_id"] == response.headers["X-Request-ID"]
    assert recent["status"] == "completed"
    assert recent["input_format"] == "docx"
    assert usage["month"]["credits_used"] == recent["credits"]


def test_failure_recorded_zero_credits(client: TestClient, auth_headers: dict[str, str]) -> None:
    response = convert_json(client, auth_headers, b"plain text", "note.txt")
    assert response.status_code == 415
    usage = client.get("/v1/usage", headers=auth_headers).json()
    assert usage["totals"]["failed"] == 1
    assert usage["totals"]["credits"] == 0
    recent = usage["recent_requests"]["items"][0]
    assert recent["status"] == "failed"
    assert recent["error_code"] == "UNSUPPORTED_FORMAT"
    assert recent["credits"] == 0


@pytest.mark.fake_ocr
def test_quota_402_precheck(client: TestClient, auth_headers: dict[str, str], app: Any) -> None:
    from app.db.repositories import user_repository

    with app.state.session_factory() as session:
        user = user_repository.get_by_email(session, "dev@example.com")
        assert user is not None
        user.monthly_credit_limit = 1
        session.commit()

    first = convert_json(client, auth_headers, build_pdf_scanned(), "scan.pdf")
    assert first.status_code == 200, first.text  # 1 OCR credit fits the limit
    second = convert_json(client, auth_headers, build_pdf_scanned(), "scan.pdf")
    assert second.status_code == 402
    error = second.json()["error"]
    assert error["code"] == "USAGE_LIMIT_EXCEEDED"
    assert error["details"]["used"] == 1 and error["details"]["limit"] == 1

    usage = client.get("/v1/usage", headers=auth_headers).json()
    assert usage["month"]["credits_used"] == 1
    assert usage["month"]["credits_remaining"] == 0
    failed = usage["recent_requests"]["items"][0]
    assert failed["error_code"] == "USAGE_LIMIT_EXCEEDED"
    assert failed["credits"] == 0  # pre-check failure never billed


def test_unlimited_quota(client: TestClient, auth_headers: dict[str, str]) -> None:
    for _ in range(3):
        assert convert_json(client, auth_headers, build_runs(), "r.docx").status_code == 200
    usage = client.get("/v1/usage", headers=auth_headers).json()
    assert usage["month"]["monthly_credit_limit"] == 0
    assert usage["month"]["credits_remaining"] is None


def test_rate_limit_429(settings: Settings) -> None:
    client = make_client(settings, rate_limit_requests=2, rate_limit_window_seconds=60)
    try:
        headers = register(client)
        for _ in range(2):
            assert convert_json(client, headers, build_runs(), "r.docx").status_code == 200
        third = convert_json(client, headers, build_runs(), "r.docx")
        assert third.status_code == 429
        assert third.json()["error"]["code"] == "RATE_LIMIT_EXCEEDED"
        assert 1 <= int(third.headers["Retry-After"]) <= 60
        # lightweight endpoints are not rate-limited (limiter guards /v1/convert)
        assert client.get("/v1/me", headers=headers).status_code == 200
    finally:
        client.__exit__(None, None, None)


def test_rate_limit_disabled(settings: Settings) -> None:
    client = make_client(settings, rate_limit_enabled=False, rate_limit_requests=1)
    try:
        headers = register(client)
        for _ in range(3):
            assert convert_json(client, headers, build_runs(), "r.docx").status_code == 200
    finally:
        client.__exit__(None, None, None)


def test_usage_series_and_pagination(client: TestClient, auth_headers: dict[str, str]) -> None:
    for _ in range(3):
        convert_json(client, auth_headers, build_runs(), "r.docx")
    usage = client.get("/v1/usage?limit=2&offset=0", headers=auth_headers).json()
    assert usage["recent_requests"]["total"] == 3
    assert len(usage["recent_requests"]["items"]) == 2
    page2 = client.get("/v1/usage?limit=2&offset=2", headers=auth_headers).json()
    assert len(page2["recent_requests"]["items"]) == 1
    assert len(usage["per_day"]) == 30  # default: last 30 days
    assert usage["per_day"][-1]["requests"] == 3
    bounded = client.get("/v1/usage?from=2026-12-10&to=2026-12-11", headers=auth_headers).json()
    assert len(bounded["per_day"]) == 2


def test_usage_bad_dates(client: TestClient, auth_headers: dict[str, str]) -> None:
    assert client.get("/v1/usage?from=not-a-date", headers=auth_headers).status_code == 422
    response = client.get("/v1/usage?from=2026-12-11&to=2026-12-10", headers=auth_headers)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "INVALID_REQUEST"


def test_key_cap(settings: Settings) -> None:
    client = make_client(settings, max_api_keys_per_user=2)
    try:
        headers = register(client)
        assert client.post("/v1/keys", json={"name": "k2"}, headers=headers).status_code == 201
        capped = client.post("/v1/keys", json={"name": "k3"}, headers=headers)
        assert capped.status_code == 422
        assert "limit" in capped.json()["error"]["message"].lower()
    finally:
        client.__exit__(None, None, None)
