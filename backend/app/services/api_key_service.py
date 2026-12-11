"""API-key service: creation, authentication (short transaction), revocation rules.

`authenticate` runs in a short session that the caller closes BEFORE any conversion
(PROMPT §2 principle 3). The last-key rule counts *usable* keys (active, not expired):
revoking the last one that can still authenticate is refused (LAST_ACTIVE_KEY) with a
single conditional UPDATE, so concurrent revokes cannot both pass. `last_used_at` writes are throttled to at most one per minute
per key (in-memory cache; correct because uvicorn runs one worker — PROMPT §6).
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.exceptions import AppError
from app.core.security import (
    extract_prefix,
    generate_key,
    hash_key,
    parse_bearer,
    verify_key,
)
from app.db.base import utcnow
from app.db.models import ApiKey
from app.db.repositories import api_key_repository, user_repository

_LAST_USED_THROTTLE_SECONDS = 60.0
_last_used_cache: dict[str, float] = {}
_cache_lock = threading.Lock()


@dataclass(frozen=True)
class AuthContext:
    user_id: str
    user_email: str
    key_id: str
    key_name: str
    key_prefix: str
    monthly_credit_limit: int  # resolved: user override or global default; 0 = unlimited


_PREFIX_ATTEMPTS = 5


def validate_expiry(expires_at: datetime | None) -> None:
    if expires_at is None:
        return
    if expires_at.tzinfo is None:
        raise AppError("INVALID_REQUEST", "expires_at must be timezone-aware.")
    if expires_at <= datetime.now(UTC):
        raise AppError("INVALID_REQUEST", "expires_at must be in the future.")


def add_key(
    session: Session,
    user_id: str,
    name: str,
    settings: Settings,
    expires_at: datetime | None = None,
) -> tuple[ApiKey, str]:
    """Insert a new key (no commit). The 32-bit public id is re-drawn on the (rare)
    collision with an existing prefix instead of failing on the unique index."""
    for _ in range(_PREFIX_ATTEMPTS):
        full_key, key_prefix = generate_key(settings.api_key_prefix)
        if not api_key_repository.prefix_exists(session, key_prefix):
            break
    else:  # pragma: no cover - 5 collisions in a row
        raise AppError("INTERNAL_ERROR", "Could not allocate a key id.")
    key = api_key_repository.create(
        session,
        user_id=user_id,
        name=name,
        key_prefix=key_prefix,
        key_hash=hash_key(settings.api_key_pepper.get_secret_value(), full_key),
        expires_at=expires_at,
    )
    return key, full_key


def create_key(
    session: Session,
    user_id: str,
    name: str,
    settings: Settings,
    expires_at: datetime | None = None,
) -> tuple[ApiKey, str]:
    validate_expiry(expires_at)
    user = user_repository.get_by_id(session, user_id)
    if user is None or not user.is_active:
        raise AppError("USER_INACTIVE", "User account is inactive.")
    usable = api_key_repository.count_usable_for_user(session, user_id, utcnow())
    if usable >= settings.max_api_keys_per_user:
        raise AppError(
            "INVALID_REQUEST",
            f"Active key limit reached ({settings.max_api_keys_per_user}); revoke one first.",
            details={"limit": settings.max_api_keys_per_user},
        )
    try:
        key, full_key = add_key(session, user_id, name, settings, expires_at)
        session.commit()
    except IntegrityError as exc:  # concurrent prefix insert: practically never
        session.rollback()
        raise AppError("INTERNAL_ERROR") from exc
    return key, full_key


def authenticate(session: Session, authorization: str | None, settings: Settings) -> AuthContext:
    if authorization is None or not authorization.strip():
        raise AppError("API_KEY_MISSING", "Missing API key (Authorization: Bearer <key>).")
    full_key = parse_bearer(authorization)
    if full_key is None:
        raise AppError("API_KEY_INVALID", "Invalid API key (expected Authorization: Bearer <key>).")
    key_prefix = extract_prefix(full_key, settings.api_key_prefix)
    if key_prefix is None:
        raise AppError("API_KEY_INVALID", "Invalid API key.")
    key = api_key_repository.get_by_prefix(session, key_prefix)
    if key is None or not verify_key(
        settings.api_key_pepper.get_secret_value(), full_key, key.key_hash
    ):
        raise AppError("API_KEY_INVALID", "Invalid API key.")
    if not key.is_active or key.revoked_at is not None:
        raise AppError("API_KEY_REVOKED", "API key has been revoked.")
    if key.expires_at is not None and key.expires_at <= datetime.now(UTC):
        raise AppError("API_KEY_EXPIRED", "API key has expired.")
    user = user_repository.get_by_id(session, key.user_id)
    if user is None or not user.is_active:
        raise AppError("USER_INACTIVE", "User account is inactive.")

    now_monotonic = time.monotonic()
    with _cache_lock:
        last = _last_used_cache.get(key.id)
        if last is None or now_monotonic - last >= _LAST_USED_THROTTLE_SECONDS:
            _last_used_cache[key.id] = now_monotonic
            api_key_repository.touch_last_used(session, key, utcnow())
    session.commit()

    limit = (
        user.monthly_credit_limit
        if user.monthly_credit_limit is not None
        else settings.usage_monthly_credit_limit
    )
    return AuthContext(
        user_id=user.id,
        user_email=user.email,
        key_id=key.id,
        key_name=key.name,
        key_prefix=key.key_prefix,
        monthly_credit_limit=limit,
    )


def list_keys(session: Session, user_id: str) -> list[ApiKey]:
    return api_key_repository.list_for_user(session, user_id)


def revoke_key(session: Session, user_id: str, key_id: str) -> ApiKey:
    key = api_key_repository.get_for_user(session, user_id, key_id)
    if key is None:
        raise AppError("KEY_NOT_FOUND", "Key not found.")
    if not key.is_active:
        return key  # idempotent
    api_key_repository.lock_user(session, user_id)
    revoked = api_key_repository.revoke_keeping_one(session, user_id, key_id, utcnow())
    session.commit()
    session.refresh(key)
    if not revoked and key.is_active:
        raise AppError("LAST_ACTIVE_KEY", "Cannot revoke the last active key.")
    return key  # revoked now, or concurrently by another request (idempotent)
