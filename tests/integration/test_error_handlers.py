from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel

from app.core.exceptions import AppError


class Body(BaseModel):
    count: int


def test_app_error_handler(app: FastAPI, client: TestClient) -> None:
    @app.get("/_test/app-error")
    def route() -> None:
        raise AppError("SERVER_BUSY", headers={"Retry-After": "7"})

    response = client.get("/_test/app-error")
    assert response.status_code == 503
    assert response.headers["Retry-After"] == "7"
    error = response.json()["error"]
    assert error["code"] == "SERVER_BUSY"
    assert error["request_id"] == response.headers["X-Request-ID"]


def test_validation_errors_sanitized(app: FastAPI, client: TestClient) -> None:
    @app.post("/_test/validate")
    def route(body: Body) -> Body:
        return body

    response = client.post("/_test/validate", json={"count": "secret-not-an-int"})
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "INVALID_REQUEST"
    details = error["details"]["errors"]
    assert details and details[0]["loc"] == ["body", "count"]
    # input values must never be echoed back
    assert "secret-not-an-int" not in response.text


def test_unhandled_exception_sanitized(app: FastAPI) -> None:
    @app.get("/_test/boom")
    def route() -> None:
        raise RuntimeError("internal details at /secret/path.py")

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/_test/boom")
    assert response.status_code == 500
    error = response.json()["error"]
    assert error["code"] == "INTERNAL_ERROR"
    assert "internal details" not in response.text
    assert "Traceback" not in response.text
    assert "/secret/path" not in response.text
