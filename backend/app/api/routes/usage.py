"""GET /v1/usage — totals, month vs quota, per-day series, recent requests (PROMPT §5)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from app.api.dependencies import require_auth
from app.api.openapi_helpers import AUTH_ERRORS, error_responses
from app.core.config import Settings
from app.core.dpop import AuthPrincipal
from app.core.exceptions import AppError
from app.db.session import get_session
from app.schemas.usage import (
    DayUsage,
    MonthUsage,
    RecentRequests,
    UsageRecordInfo,
    UsageResponse,
    UsageTotals,
)
from app.services import usage_service

router = APIRouter(tags=["usage"])


def _parse_date(value: str | None, name: str) -> date | None:
    if value is None:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise AppError("INVALID_REQUEST", f"{name} must be an ISO date (YYYY-MM-DD).") from exc


@router.get(
    "/v1/usage",
    operation_id="getUsage",
    response_model=UsageResponse,
    responses=error_responses(*AUTH_ERRORS, "INVALID_REQUEST"),
)
def get_usage(
    request: Request,
    date_from: str | None = Query(default=None, alias="from"),
    date_to: str | None = Query(default=None, alias="to"),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    auth: AuthPrincipal = Depends(require_auth),
    session: Session = Depends(get_session),
) -> UsageResponse:
    settings: Settings = request.app.state.settings
    today = datetime.now(UTC).date()
    to = _parse_date(date_to, "to") or today
    frm = _parse_date(date_from, "from") or (to - timedelta(days=29))
    if frm > to:
        raise AppError("INVALID_REQUEST", "'from' must not be after 'to'.")
    if (to - frm).days > 366:
        raise AppError("INVALID_REQUEST", "Date range too large (max 366 days).")

    totals = usage_service.totals(session, auth.sub)
    used = usage_service.credits_this_month(session, auth.sub)
    limit_value = settings.usage_monthly_credit_limit
    items, total = usage_service.recent(session, auth.sub, limit, offset)
    return UsageResponse(
        totals=UsageTotals(**totals),
        month=MonthUsage(
            month=today.strftime("%Y-%m"),
            credits_used=used,
            monthly_credit_limit=limit_value,
            credits_remaining=max(0, limit_value - used) if limit_value > 0 else None,
        ),
        per_day=[DayUsage(**row) for row in usage_service.per_day(session, auth.sub, frm, to)],
        recent_requests=RecentRequests(
            items=[
                UsageRecordInfo(
                    request_id=r.request_id,
                    status=r.status,
                    error_code=r.error_code,
                    input_format=r.input_format,
                    bytes_in=r.bytes_in,
                    page_count=r.page_count,
                    native_pages=r.native_pages,
                    ocr_pages=r.ocr_pages,
                    credits=r.credits,
                    language=r.language,
                    processing_time_ms=r.processing_time_ms,
                    created_at=r.created_at,
                )
                for r in items
            ],
            total=total,
            limit=limit,
            offset=offset,
        ),
    )
