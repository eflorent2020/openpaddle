"""POST /v1/users — registration (gated by REGISTRATION_ENABLED)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from app.api.openapi_helpers import error_responses
from app.core.config import Settings
from app.core.exceptions import AppError
from app.db.session import get_session
from app.schemas.keys import KeyCreatedResponse
from app.schemas.users import RegistrationResponse, UserCreate, UserResponse
from app.services import user_service

router = APIRouter(tags=["users"])


def registration_open(request: Request) -> None:
    """Runs before body validation: a closed registration answers 403 to everyone and
    never reveals the request schema through validation errors."""
    settings: Settings = request.app.state.settings
    if not settings.is_registration_enabled:
        raise AppError("REGISTRATION_DISABLED", "Registration is disabled.")


def _key_created(key: object, plaintext: str) -> KeyCreatedResponse:
    from app.db.models import ApiKey

    assert isinstance(key, ApiKey)
    return KeyCreatedResponse(
        id=key.id,
        name=key.name,
        key_prefix=key.key_prefix,
        is_active=key.is_active,
        expires_at=key.expires_at,
        last_used_at=key.last_used_at,
        revoked_at=key.revoked_at,
        created_at=key.created_at,
        key=plaintext,
    )


@router.post(
    "/v1/users",
    operation_id="registerUser",
    response_model=RegistrationResponse,
    status_code=201,
    dependencies=[Depends(registration_open)],
    responses=error_responses(
        "REGISTRATION_DISABLED", "EMAIL_ALREADY_REGISTERED", "INVALID_REQUEST"
    ),
)
def register_user(
    body: UserCreate, request: Request, session: Session = Depends(get_session)
) -> RegistrationResponse:
    settings: Settings = request.app.state.settings
    user, key, plaintext = user_service.register_user(session, body.email, settings)
    return RegistrationResponse(
        user=UserResponse(
            id=user.id,
            email=user.email,
            is_active=user.is_active,
            monthly_credit_limit=user.monthly_credit_limit,
            created_at=user.created_at,
        ),
        api_key=_key_created(key, plaintext),
    )
