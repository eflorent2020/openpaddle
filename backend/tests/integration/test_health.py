from __future__ import annotations

from fastapi.testclient import TestClient


def test_healthz(client: TestClient) -> None:
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert response.headers["X-Request-ID"]


def test_readyz(client: TestClient) -> None:
    response = client.get("/readyz")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ready"
    assert body["checks"]["database"] == "ok"
    assert body["checks"]["ocr_pool"] == "not_configured"  # test default: OCR_ENGINE=none


def test_request_id_unique_and_server_generated(client: TestClient) -> None:
    first = client.get("/healthz")
    second = client.get("/healthz")
    assert first.headers["X-Request-ID"] != second.headers["X-Request-ID"]
    assert len(first.headers["X-Request-ID"]) == 32  # uuid4 hex
    # A client-supplied ID is never adopted (it becomes a unique DB key in Phase 7).
    sent = client.get("/healthz", headers={"X-Request-ID": "my-trace-id"})
    replay = client.get("/healthz", headers={"X-Request-ID": "my-trace-id"})
    assert sent.headers["X-Request-ID"] != "my-trace-id"
    assert sent.headers["X-Request-ID"] != replay.headers["X-Request-ID"]


def test_unknown_route_error_envelope(client: TestClient) -> None:
    response = client.get("/definitely-not-a-route")
    assert response.status_code == 404
    body = response.json()
    assert set(body) == {"error"}
    error = body["error"]
    assert error["code"] == "NOT_FOUND"
    assert error["message"] == "Resource not found."
    assert error["request_id"] == response.headers["X-Request-ID"]


def test_wrong_method_error_envelope(client: TestClient) -> None:
    response = client.post("/healthz")
    assert response.status_code == 405
    assert response.json()["error"]["code"] == "METHOD_NOT_ALLOWED"
    assert response.headers["Allow"] == "GET"


def test_importing_main_has_no_side_effects() -> None:
    import app.main

    assert not hasattr(app.main, "app")  # served via `uvicorn --factory`


def test_readyz_database_failure(client: TestClient) -> None:
    from sqlalchemy import create_engine

    app = client.app
    original = app.state.db_engine
    app.state.db_engine = create_engine("sqlite:////nonexistent-dir-xyz/sub/db.sqlite")
    try:
        response = client.get("/readyz")
        assert response.status_code == 503
        body = response.json()
        assert body["status"] == "not_ready"
        assert body["checks"]["database"] == "error"
    finally:
        app.state.db_engine = original


def test_docs_toggle(settings: object) -> None:
    from fastapi.testclient import TestClient as TC

    from app.core.config import Settings
    from app.main import create_app

    assert isinstance(settings, Settings)
    off = settings.model_copy(update={"docs_enabled": False})
    with TC(create_app(off)) as c:
        assert c.get("/docs").status_code == 404
    on = settings.model_copy(update={"docs_enabled": True})
    with TC(create_app(on)) as c:
        assert c.get("/docs").status_code == 200


def test_readyz_tracks_fake_pool_loading_then_ok(settings) -> None:  # type: ignore[no-untyped-def]
    import time

    from app.main import create_app

    app = create_app(settings.model_copy(update={"ocr_engine": "fake"}))
    with TestClient(app) as client:
        states = []
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            body = client.get("/readyz").json()
            states.append(body["checks"]["ocr_pool"])
            if states[-1] == "ok":
                break
            time.sleep(0.1)
        assert states[-1] == "ok"
        assert set(states) <= {"loading", "ok"}
        assert app.state.conversion_service is not None
