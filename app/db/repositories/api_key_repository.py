"""API-key repository — prefix lookup, never secrets (PROMPT §4/§6)."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import ColumnElement, and_, func, or_, select, update
from sqlalchemy.orm import Session, aliased

from app.db.models import ApiKey, User


def _usable(key: type[ApiKey], now: datetime) -> ColumnElement[bool]:
    """Active, not revoked, not expired: a key that can still authenticate."""
    return and_(
        key.is_active.is_(True),
        key.revoked_at.is_(None),
        or_(key.expires_at.is_(None), key.expires_at > now),
    )


def get_by_prefix(session: Session, key_prefix: str) -> ApiKey | None:
    return session.scalar(select(ApiKey).where(ApiKey.key_prefix == key_prefix))


def prefix_exists(session: Session, key_prefix: str) -> bool:
    return session.scalar(select(ApiKey.id).where(ApiKey.key_prefix == key_prefix)) is not None


def get_for_user(session: Session, user_id: str, key_id: str) -> ApiKey | None:
    return session.scalar(select(ApiKey).where(ApiKey.id == key_id, ApiKey.user_id == user_id))


def create(
    session: Session,
    user_id: str,
    name: str,
    key_prefix: str,
    key_hash: str,
    expires_at: datetime | None = None,
) -> ApiKey:
    key = ApiKey(
        user_id=user_id, name=name, key_prefix=key_prefix, key_hash=key_hash, expires_at=expires_at
    )
    session.add(key)
    session.flush()
    return key


def list_for_user(session: Session, user_id: str) -> list[ApiKey]:
    return list(
        session.scalars(select(ApiKey).where(ApiKey.user_id == user_id).order_by(ApiKey.created_at))
    )


def count_usable_for_user(session: Session, user_id: str, now: datetime) -> int:
    return int(
        session.scalar(
            select(func.count())
            .select_from(ApiKey)
            .where(ApiKey.user_id == user_id, _usable(ApiKey, now))
        )
        or 0
    )


def lock_user(session: Session, user_id: str) -> None:
    """Row lock on the user (PostgreSQL); a no-op on SQLite, where the conditional UPDATE
    below is atomic because writes are serialized."""
    session.execute(select(User.id).where(User.id == user_id).with_for_update())


def revoke_keeping_one(session: Session, user_id: str, key_id: str, now: datetime) -> bool:
    """Revoke `key_id` in ONE conditional UPDATE: only if the key is unusable anyway, or
    another usable key of the user remains. False = refused (it is the last usable key)
    or already revoked. Atomic, so two concurrent revokes cannot both pass the check."""
    other = aliased(ApiKey)
    another_usable = (
        select(other.id)
        .where(other.user_id == user_id, other.id != key_id, _usable(other, now))
        .exists()
    )
    result = session.execute(
        update(ApiKey)
        .where(
            ApiKey.id == key_id,
            ApiKey.user_id == user_id,
            ApiKey.is_active.is_(True),
            or_(~_usable(ApiKey, now), another_usable),
        )
        .values(is_active=False, revoked_at=now)
        .execution_options(synchronize_session=False)
    )
    return bool(getattr(result, "rowcount", 0))


def touch_last_used(session: Session, key: ApiKey, now: datetime) -> None:
    key.last_used_at = now
    session.flush()
