"""User repository — portable SQLAlchemy only (no SQLite-specific SQL)."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import User


def get_by_id(session: Session, user_id: str) -> User | None:
    return session.get(User, user_id)


def get_by_email(session: Session, email: str) -> User | None:
    return session.scalar(select(User).where(User.email == email))


def create(session: Session, email: str, monthly_credit_limit: int | None = None) -> User:
    user = User(email=email, monthly_credit_limit=monthly_credit_limit)
    session.add(user)
    session.flush()
    return user


def list_users(session: Session) -> list[User]:
    return list(session.scalars(select(User).order_by(User.created_at)))


def set_active(session: Session, user: User, active: bool) -> User:
    user.is_active = active
    session.flush()
    return user
