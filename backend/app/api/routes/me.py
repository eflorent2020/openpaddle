"""GET /v1/me — the token's identity (sub, sid) and this month's quota."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from app.api.dependencies import require_auth
from app.api.openapi_helpers import AUTH_ERRORS, error_responses
from app.core.config import Settings
from app.core.dpop import AuthPrincipal
from app.db.session import get_session
from app.schemas.me import MeResponse, QuotaStatus
from app.services import usage_service

router = APIRouter(tags=["me"])


@router.get(
    "/v1/me",
    operation_id="getCurrentUser",
    response_model=MeResponse,
    responses=error_responses(*AUTH_ERRORS),
)
def get_me(
    request: Request,
    auth: AuthPrincipal = Depends(require_auth),
    session: Session = Depends(get_session),
) -> MeResponse:
    settings: Settings = request.app.state.settings
    used = usage_service.credits_this_month(session, auth.sub)
    limit = settings.usage_monthly_credit_limit
    return MeResponse(
        sub=auth.sub,
        sid=auth.sid,
        quota=QuotaStatus(
            monthly_credit_limit=limit,
            credits_used_this_month=used,
            credits_remaining=max(0, limit - used) if limit > 0 else None,
        ),
    )
