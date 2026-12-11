"""Key management + /v1/me (PROMPT §5). Secrets never leave except at creation."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.dependencies import require_auth
from app.api.openapi_helpers import AUTH_ERRORS, error_responses
from app.core.config import Settings
from app.db.models import ApiKey, UsageRecord
from app.db.session import get_session
from app.schemas.keys import KeyCreate, KeyCreatedResponse, KeyInfo, QuotaStatus
from app.schemas.users import MeResponse, UserResponse
from app.services import api_key_service
from app.services.api_key_service import AuthContext

router = APIRouter(tags=["keys"])


def _key_info(key: ApiKey) -> KeyInfo:
    return KeyInfo(
        id=key.id,
        name=key.name,
        key_prefix=key.key_prefix,
        is_active=key.is_active,
        expires_at=key.expires_at,
        last_used_at=key.last_used_at,
        revoked_at=key.revoked_at,
        created_at=key.created_at,
    )


@router.get(
    "/v1/me",
    operation_id="getCurrentUser",
    response_model=MeResponse,
    responses=error_responses(*AUTH_ERRORS),
)
def get_me(
    request: Request,
    auth: AuthContext = Depends(require_auth),
    session: Session = Depends(get_session),
) -> MeResponse:
    from app.db.repositories import user_repository

    user = user_repository.get_by_id(session, auth.user_id)
    assert user is not None  # auth just verified it
    key = session.get(ApiKey, auth.key_id)
    assert key is not None
    month_start = datetime.now(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    used = int(
        session.scalar(
            select(func.coalesce(func.sum(UsageRecord.credits), 0)).where(
                UsageRecord.user_id == auth.user_id,
                UsageRecord.created_at >= month_start,
                UsageRecord.status == "completed",
            )
        )
        or 0
    )
    limit = auth.monthly_credit_limit
    return MeResponse(
        user=UserResponse(
            id=user.id,
            email=user.email,
            is_active=user.is_active,
            monthly_credit_limit=user.monthly_credit_limit,
            created_at=user.created_at,
        ),
        key=_key_info(key),
        quota=QuotaStatus(
            monthly_credit_limit=limit,
            credits_used_this_month=used,
            credits_remaining=max(0, limit - used) if limit > 0 else None,
        ),
    )


@router.get(
    "/v1/keys",
    operation_id="listKeys",
    response_model=list[KeyInfo],
    responses=error_responses(*AUTH_ERRORS),
)
def list_keys(
    auth: AuthContext = Depends(require_auth), session: Session = Depends(get_session)
) -> list[KeyInfo]:
    return [_key_info(key) for key in api_key_service.list_keys(session, auth.user_id)]


@router.post(
    "/v1/keys",
    operation_id="createKey",
    response_model=KeyCreatedResponse,
    status_code=201,
    responses=error_responses(*AUTH_ERRORS, "INVALID_REQUEST"),
)
def create_key(
    body: KeyCreate,
    request: Request,
    auth: AuthContext = Depends(require_auth),
    session: Session = Depends(get_session),
) -> KeyCreatedResponse:
    settings: Settings = request.app.state.settings
    key, plaintext = api_key_service.create_key(
        session, auth.user_id, body.name, settings, body.expires_at
    )
    info = _key_info(key)
    return KeyCreatedResponse(**info.model_dump(), key=plaintext)


@router.delete(
    "/v1/keys/{key_id}",
    operation_id="revokeKey",
    response_model=KeyInfo,
    responses=error_responses(*AUTH_ERRORS, "KEY_NOT_FOUND", "LAST_ACTIVE_KEY", "INVALID_REQUEST"),
)
def revoke_key(
    key_id: str,
    auth: AuthContext = Depends(require_auth),
    session: Session = Depends(get_session),
) -> KeyInfo:
    return _key_info(api_key_service.revoke_key(session, auth.user_id, key_id))
