"""User service: registration (gated) and admin creation (always available)."""

from __future__ import annotations

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.exceptions import AppError
from app.core.security import is_valid_email, normalize_email
from app.db.models import ApiKey, User
from app.db.repositories import user_repository
from app.services.api_key_service import add_key


def create_user_with_first_key(
    session: Session, email: str, settings: Settings
) -> tuple[User, ApiKey, str]:
    """Create a user + first API key; returns the plaintext exactly once."""
    email = normalize_email(email)
    if not is_valid_email(email):
        raise AppError("INVALID_REQUEST", "Invalid email address.")
    if user_repository.get_by_email(session, email) is not None:
        raise AppError("EMAIL_ALREADY_REGISTERED", "Email is already registered.")
    try:
        user = user_repository.create(session, email)
        key, full_key = add_key(session, user.id, "default", settings)
        session.commit()
    except IntegrityError as exc:  # concurrent registration of the same email
        session.rollback()
        raise AppError("EMAIL_ALREADY_REGISTERED", "Email is already registered.") from exc
    return user, key, full_key


def register_user(session: Session, email: str, settings: Settings) -> tuple[User, ApiKey, str]:
    if not settings.is_registration_enabled:
        raise AppError("REGISTRATION_DISABLED", "Registration is disabled.")
    return create_user_with_first_key(session, email, settings)
