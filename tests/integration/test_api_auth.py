"""Auth & user/key endpoint integration tests (Phase 6 gate)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app


def test_registration_returns_plaintext_once(client: TestClient) -> None:
    response = client.post("/v1/users", json={"email": "Dev@Example.com"})
    assert response.status_code == 201
    body = response.json()
    assert body["user"]["email"] == "dev@example.com"  # lowercased
    key = body["api_key"]
    assert key["key"].startswith("ocr_")
    assert key["key_prefix"] in key["key"]
    assert response.headers["X-Request-ID"]


def test_registration_duplicate(client: TestClient, registration: dict[str, Any]) -> None:
    response = client.post("/v1/users", json={"email": "dev@example.com"})
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "EMAIL_ALREADY_REGISTERED"


def test_registration_invalid_email(client: TestClient) -> None:
    response = client.post("/v1/users", json={"email": "not-an-email"})
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "INVALID_REQUEST"


def test_registration_disabled(settings: Settings, migrated_client: Any) -> None:
    app = create_app(settings.model_copy(update={"registration_enabled": False}))
    with migrated_client(app) as client:
        response = client.post("/v1/users", json={"email": "x@y.test"})
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "REGISTRATION_DISABLED"


def test_me(client: TestClient, auth_headers: dict[str, str]) -> None:
    response = client.get("/v1/me", headers=auth_headers)
    assert response.status_code == 200
    body = response.json()
    assert body["user"]["email"] == "dev@example.com"
    assert body["key"]["key_prefix"].startswith("ocr_")
    assert "key" not in body["key"]  # never the secret
    assert body["quota"]["monthly_credit_limit"] == 0
    assert body["quota"]["credits_remaining"] is None


def test_auth_missing(client: TestClient) -> None:
    response = client.get("/v1/me")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "API_KEY_MISSING"


def test_auth_invalid(client: TestClient) -> None:
    for value in ("Bearer garbage", "Bearer ocr_deadbeef_secret", "Basic abc"):
        response = client.get("/v1/me", headers={"Authorization": value})
        assert response.status_code == 401
        assert response.json()["error"]["code"] == "API_KEY_INVALID"


def test_auth_revoked(client: TestClient, auth_headers: dict[str, str]) -> None:
    created = client.post("/v1/keys", json={"name": "second"}, headers=auth_headers)
    assert created.status_code == 201
    me = client.get("/v1/me", headers=auth_headers).json()
    revoked = client.delete(f"/v1/keys/{me['key']['id']}", headers=auth_headers)
    assert revoked.status_code == 200
    assert revoked.json()["is_active"] is False
    response = client.get("/v1/me", headers=auth_headers)
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "API_KEY_REVOKED"


def expire_key(app: Any, key_id: str) -> None:
    from app.db.models import ApiKey

    with app.state.session_factory() as session:
        key = session.get(ApiKey, key_id)
        assert key is not None
        key.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        session.commit()


def test_auth_expired(client: TestClient, auth_headers: dict[str, str], app: Any) -> None:
    soon = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    created = client.post(
        "/v1/keys", json={"name": "expiring", "expires_at": soon}, headers=auth_headers
    )
    assert created.status_code == 201
    expire_key(app, created.json()["id"])
    response = client.get("/v1/me", headers={"Authorization": f"Bearer {created.json()['key']}"})
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "API_KEY_EXPIRED"


def test_auth_inactive_user(client: TestClient, auth_headers: dict[str, str], app: Any) -> None:
    from app.db.repositories import user_repository

    with app.state.session_factory() as session:
        user = user_repository.get_by_email(session, "dev@example.com")
        assert user is not None
        user_repository.set_active(session, user, False)
        session.commit()
    response = client.get("/v1/me", headers=auth_headers)
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "USER_INACTIVE"


def test_keys_list_create_revoke(client: TestClient, auth_headers: dict[str, str]) -> None:
    listed = client.get("/v1/keys", headers=auth_headers)
    assert listed.status_code == 200
    keys = listed.json()
    assert len(keys) == 1
    assert all("key" not in k and "key_hash" not in k for k in keys)

    created = client.post("/v1/keys", json={"name": "extra"}, headers=auth_headers)
    assert created.status_code == 201
    new_key = created.json()
    assert new_key["key"].startswith("ocr_")

    revoked = client.delete(f"/v1/keys/{new_key['id']}", headers=auth_headers)
    assert revoked.status_code == 200
    again = client.delete(f"/v1/keys/{new_key['id']}", headers=auth_headers)
    assert again.status_code == 200  # idempotent


def test_last_active_key_rule(client: TestClient, auth_headers: dict[str, str]) -> None:
    me = client.get("/v1/me", headers=auth_headers).json()
    response = client.delete(f"/v1/keys/{me['key']['id']}", headers=auth_headers)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "LAST_ACTIVE_KEY"


def test_revoke_other_users_key(client: TestClient, auth_headers: dict[str, str]) -> None:
    other = client.post("/v1/users", json={"email": "other@example.com"})
    other_key_id = other.json()["api_key"]["id"]
    response = client.delete(f"/v1/keys/{other_key_id}", headers=auth_headers)
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "KEY_NOT_FOUND"


def test_error_envelope_has_request_id(client: TestClient) -> None:
    response = client.get("/v1/me")
    assert response.json()["error"]["request_id"] == response.headers["X-Request-ID"]


# ---- review regressions (Phase 6)


def test_key_expiry_must_be_future_and_aware(
    client: TestClient, auth_headers: dict[str, str]
) -> None:
    past = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    naive = datetime.now().replace(year=2099).isoformat()
    for value in (past, naive):
        response = client.post(
            "/v1/keys", json={"name": "x", "expires_at": value}, headers=auth_headers
        )
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "INVALID_REQUEST"


def test_expired_keys_do_not_count_for_the_last_key_rule(
    client: TestClient, auth_headers: dict[str, str], app: Any
) -> None:
    soon = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    other = client.post("/v1/keys", json={"name": "b", "expires_at": soon}, headers=auth_headers)
    expire_key(app, other.json()["id"])
    me = client.get("/v1/me", headers=auth_headers).json()
    response = client.delete(f"/v1/keys/{me['key']['id']}", headers=auth_headers)
    assert response.status_code == 409  # the expired key cannot log in: this is the last one
    # the expired key itself can always be revoked
    assert client.delete(f"/v1/keys/{other.json()['id']}", headers=auth_headers).status_code == 200


def test_concurrent_revokes_keep_one_usable_key(
    client: TestClient, auth_headers: dict[str, str], app: Any
) -> None:
    import threading

    from app.core.exceptions import AppError
    from app.services import api_key_service

    second = client.post("/v1/keys", json={"name": "second"}, headers=auth_headers).json()
    me = client.get("/v1/me", headers=auth_headers).json()
    user_id, ids = me["user"]["id"], [me["key"]["id"], second["id"]]
    barrier = threading.Barrier(2)
    outcomes: list[str] = []

    def revoke(key_id: str) -> None:
        with app.state.session_factory() as session:
            barrier.wait()
            try:
                api_key_service.revoke_key(session, user_id, key_id)
                outcomes.append("revoked")
            except AppError as exc:
                outcomes.append(exc.code)

    threads = [threading.Thread(target=revoke, args=(k,)) for k in ids]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    assert sorted(outcomes) == ["LAST_ACTIVE_KEY", "revoked"]


def test_active_key_cap(settings: Settings, migrated_client: Any) -> None:
    capped = settings.model_copy(update={"max_api_keys_per_user": 2})
    with migrated_client(create_app(capped)) as c:
        key = c.post("/v1/users", json={"email": "cap@example.com"}).json()["api_key"]["key"]
        headers = {"Authorization": f"Bearer {key}"}
        assert c.post("/v1/keys", json={"name": "2"}, headers=headers).status_code == 201
        third = c.post("/v1/keys", json={"name": "3"}, headers=headers)
        assert third.status_code == 422
        assert third.json()["error"]["details"] == {"limit": 2}


def test_closed_registration_answers_403_before_validation(settings: Settings) -> None:
    app = create_app(settings.model_copy(update={"registration_enabled": False}))
    with TestClient(app) as c:
        for body in ({"email": "a@b.fr"}, {"nope": 1}, {}):
            response = c.post("/v1/users", json=body)
            assert response.status_code == 403
            assert response.json()["error"]["code"] == "REGISTRATION_DISABLED"


def test_registration_race_maps_to_409(
    client: TestClient, registration: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.db.repositories import user_repository

    monkeypatch.setattr(user_repository, "get_by_email", lambda session, email: None)
    response = client.post("/v1/users", json={"email": "dev@example.com"})
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "EMAIL_ALREADY_REGISTERED"
