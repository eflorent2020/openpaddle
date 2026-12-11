"""Usage metering (PROMPT §6/§7): short transactions AFTER processing, never during.

Credits are whole integers: ceil(ocr_pages * CREDIT_PER_OCR_PAGE +
native_pages * CREDIT_PER_NATIVE_PAGE). Failed conversions record credits = 0
(diagnostics + rate limits, never billed). Aggregations use portable SQL only.
"""

from __future__ import annotations

import math
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import UsageRecord


def compute_credits(native_pages: int, ocr_pages: int, settings: Settings) -> int:
    return math.ceil(
        ocr_pages * settings.credit_per_ocr_page + native_pages * settings.credit_per_native_page
    )


def month_start(now: datetime | None = None) -> datetime:
    now = now or datetime.now(UTC)
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def record(
    session: Session,
    *,
    request_id: str,
    user_id: str,
    api_key_id: str,
    status: str,
    input_format: str,
    bytes_in: int,
    page_count: int = 0,
    native_pages: int = 0,
    ocr_pages: int = 0,
    credits: int = 0,
    error_code: str | None = None,
    language: str | None = None,
    processing_time_ms: int = 0,
) -> UsageRecord:
    entry = UsageRecord(
        request_id=request_id,
        user_id=user_id,
        api_key_id=api_key_id,
        status=status,
        error_code=error_code,
        input_format=input_format,
        bytes_in=bytes_in,
        page_count=page_count,
        native_pages=native_pages,
        ocr_pages=ocr_pages,
        credits=credits,
        language=language,
        processing_time_ms=processing_time_ms,
    )
    session.add(entry)
    session.commit()
    return entry


def credits_this_month(session: Session, user_id: str, now: datetime | None = None) -> int:
    return int(
        session.scalar(
            select(func.coalesce(func.sum(UsageRecord.credits), 0)).where(
                UsageRecord.user_id == user_id,
                UsageRecord.status == "completed",
                UsageRecord.created_at >= month_start(now),
            )
        )
        or 0
    )


def totals(session: Session, user_id: str) -> dict[str, int]:
    row = session.execute(
        select(
            func.count(UsageRecord.id),
            func.coalesce(func.sum(UsageRecord.credits), 0),
            func.coalesce(func.sum(UsageRecord.native_pages), 0),
            func.coalesce(func.sum(UsageRecord.ocr_pages), 0),
            func.coalesce(func.sum(UsageRecord.bytes_in), 0),
            func.coalesce(func.sum(case((UsageRecord.status == "completed", 1), else_=0)), 0),
            func.coalesce(func.sum(case((UsageRecord.status == "failed", 1), else_=0)), 0),
        ).where(UsageRecord.user_id == user_id)
    ).one()
    return {
        "requests": int(row[0]),
        "credits": int(row[1]),
        "native_pages": int(row[2]),
        "ocr_pages": int(row[3]),
        "bytes_in": int(row[4]),
        "completed": int(row[5]),
        "failed": int(row[6]),
    }


def per_day(
    session: Session, user_id: str, date_from: date, date_to: date
) -> list[dict[str, object]]:
    """Requests + credits per UTC day in [from, to]; missing days filled with zeros."""
    start = datetime.combine(date_from, datetime.min.time(), tzinfo=UTC)
    end = datetime.combine(date_to + timedelta(days=1), datetime.min.time(), tzinfo=UTC)
    day = func.date(UsageRecord.created_at)
    rows = session.execute(
        select(day, func.count(UsageRecord.id), func.coalesce(func.sum(UsageRecord.credits), 0))
        .where(
            UsageRecord.user_id == user_id,
            UsageRecord.created_at >= start,
            UsageRecord.created_at < end,
        )
        .group_by(day)
    ).all()
    by_day = {str(row[0]): (int(row[1]), int(row[2])) for row in rows}
    out: list[dict[str, object]] = []
    current = date_from
    while current <= date_to:
        key = current.isoformat()
        requests, credits = by_day.get(key, (0, 0))
        out.append({"date": key, "requests": requests, "credits": credits})
        current += timedelta(days=1)
    return out


def recent(
    session: Session, user_id: str, limit: int, offset: int
) -> tuple[list[UsageRecord], int]:
    total = int(
        session.scalar(select(func.count(UsageRecord.id)).where(UsageRecord.user_id == user_id))
        or 0
    )
    items = list(
        session.scalars(
            select(UsageRecord)
            .where(UsageRecord.user_id == user_id)
            .order_by(UsageRecord.created_at.desc(), UsageRecord.id.desc())
            .limit(limit)
            .offset(offset)
        )
    )
    return items, total
