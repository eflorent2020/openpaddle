from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.base import Base
from app.db.models import UsageRecord
from app.db.session import create_db_engine, create_session_factory
from app.services import usage_service


@pytest.fixture
def session(tmp_path: Path):
    from app.db.models import ApiKey, User

    settings = Settings(
        _env_file=None, database_url=f"sqlite:///{tmp_path}/usage.db", api_key_pepper="x" * 32
    )
    engine = create_db_engine(settings)
    Base.metadata.create_all(engine)
    factory = create_session_factory(engine)
    with factory() as s:
        user = User(id="u1", email="u1@example.com")
        s.add(user)
        s.add(ApiKey(id="k1", user_id="u1", name="k", key_prefix="ocr_u1", key_hash="h" * 64))
        s.commit()
        yield s
    engine.dispose()


def test_compute_credits_ceil(settings: Settings) -> None:
    assert usage_service.compute_credits(0, 1, settings) == 1
    assert usage_service.compute_credits(3, 0, settings) == 1  # ceil(0.3)
    assert usage_service.compute_credits(10, 0, settings) == 1
    assert usage_service.compute_credits(1, 1, settings) == 2  # ceil(1.1)
    assert usage_service.compute_credits(0, 0, settings) == 0


def _record(
    session: Session,
    request_id: str,
    credits: int,
    status: str = "completed",
    created: datetime | None = None,
) -> UsageRecord:
    entry = usage_service.record(
        session,
        request_id=request_id,
        user_id="u1",
        api_key_id="k1",
        status=status,
        input_format="pdf",
        bytes_in=100,
        credits=credits,
        native_pages=1 if status == "completed" else 0,
    )
    if created is not None:
        entry.created_at = created
        session.commit()
    return entry


def test_month_sum_excludes_failed_and_previous_month(session: Session) -> None:
    now = datetime.now(UTC)
    previous = now.replace(day=1) - timedelta(days=1)
    _record(session, "r1", 2)
    _record(session, "r2", 5, status="failed")  # failed never billed
    _record(session, "r3", 7, created=previous)
    assert usage_service.credits_this_month(session, "u1") == 2


def test_totals_and_per_day(session: Session) -> None:
    today = datetime.now(UTC).date()
    _record(session, "r1", 2)
    _record(session, "r2", 0, status="failed")
    totals = usage_service.totals(session, "u1")
    assert totals["requests"] == 2
    assert totals["completed"] == 1 and totals["failed"] == 1
    assert totals["credits"] == 2
    days = usage_service.per_day(session, "u1", today - timedelta(days=2), today)
    assert len(days) == 3
    assert days[-1]["requests"] == 2 and days[-1]["credits"] == 2
    assert days[0]["requests"] == 0  # zero-filled


def test_recent_pagination(session: Session) -> None:
    for i in range(5):
        _record(session, f"r{i}", 1)
    items, total = usage_service.recent(session, "u1", limit=2, offset=0)
    assert total == 5 and len(items) == 2
    items2, _ = usage_service.recent(session, "u1", limit=2, offset=2)
    assert {r.request_id for r in items}.isdisjoint({r.request_id for r in items2})
