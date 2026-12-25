from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.base import Base, UTCDateTime
from app.db.models import UsageRecord
from app.db.session import create_db_engine, create_session_factory


def test_sqlite_pragmas(tmp_path: Path) -> None:
    settings = Settings(_env_file=None, database_url=f"sqlite:///{tmp_path}/pragma.db")
    engine = create_db_engine(settings)
    with engine.connect() as conn:
        assert conn.execute(text("PRAGMA journal_mode")).scalar() == "wal"
        assert conn.execute(text("PRAGMA foreign_keys")).scalar() == 1
        assert conn.execute(text("PRAGMA busy_timeout")).scalar() == 5000
        assert conn.execute(text("PRAGMA synchronous")).scalar() == 1  # NORMAL
    engine.dispose()


def test_utc_datetime_roundtrip(tmp_path: Path) -> None:
    engine = create_engine(f"sqlite:///{tmp_path}/dt.db")
    Base.metadata.create_all(engine)
    paris = timezone(timedelta(hours=2))
    moment = datetime(2026, 12, 10, 18, 30, tzinfo=paris)
    with Session(engine) as session:
        record = UsageRecord(
            request_id="r-dt",
            user_id="u1",
            device_id="d1",
            status="completed",
            input_format="pdf",
            bytes_in=1,
            page_count=1,
            native_pages=1,
            ocr_pages=0,
            credits=0,
            processing_time_ms=1,
            created_at=moment,
        )
        session.add(record)
        session.commit()
        record_id = record.id
    with Session(engine) as session:
        loaded = session.get(UsageRecord, record_id)
        assert loaded is not None
        assert loaded.created_at.tzinfo == UTC
        assert loaded.created_at == moment  # same instant, normalized to UTC
        assert loaded.created_at.hour == 16
    engine.dispose()


def test_naive_datetime_rejected(tmp_path: Path) -> None:
    from sqlalchemy.exc import StatementError

    engine = create_engine(f"sqlite:///{tmp_path}/naive.db")
    Base.metadata.create_all(engine)
    with Session(engine) as session, pytest.raises(StatementError, match="naive datetimes"):
        session.add(
            UsageRecord(
                request_id="r-naive",
                user_id="u1",
                device_id="d1",
                status="completed",
                input_format="pdf",
                bytes_in=1,
                page_count=1,
                native_pages=1,
                ocr_pages=0,
                credits=0,
                processing_time_ms=1,
                created_at=datetime(2026, 1, 1),
            )
        )
        session.commit()
    engine.dispose()


def test_model_defaults_and_schema(tmp_path: Path) -> None:
    engine = create_engine(f"sqlite:///{tmp_path}/schema.db")
    Base.metadata.create_all(engine)  # tests may create_all; Alembic owns non-test schemas
    tables = set(inspect(engine).get_table_names())
    assert tables == {"usage_records"}  # identity lives in alex-app.fr: no users/keys tables
    with Session(engine) as session:
        record = UsageRecord(
            request_id="r1",
            user_id="11111111-1111-4111-8111-111111111111",  # token sub
            device_id="22222222-2222-4222-8222-222222222222",  # token sid
            status="completed",
            input_format="pdf",
            bytes_in=10,
            page_count=1,
            native_pages=1,
            ocr_pages=0,
            credits=0,
            processing_time_ms=5,
        )
        session.add(record)
        session.commit()
        assert len(record.id) == 36
        assert record.created_at.tzinfo is not None
    engine.dispose()


def test_session_factory(tmp_path: Path) -> None:
    settings = Settings(_env_file=None, database_url=f"sqlite:///{tmp_path}/sf.db")
    engine = create_db_engine(settings)
    factory = create_session_factory(engine)
    Base.metadata.create_all(engine)
    with factory() as session:
        session.add(
            UsageRecord(
                request_id="r-sf",
                user_id="u1",
                device_id="d1",
                status="failed",
                input_format="pdf",
                bytes_in=1,
                page_count=0,
                native_pages=0,
                ocr_pages=0,
                credits=0,
                processing_time_ms=1,
            )
        )
        session.commit()
    with factory() as session:
        assert session.query(UsageRecord).count() == 1
    engine.dispose()


def test_utc_datetime_type_decorator_direct() -> None:
    dt_type = UTCDateTime()
    aware = datetime(2026, 1, 1, tzinfo=UTC)
    assert dt_type.process_bind_param(aware, None) == aware  # type: ignore[arg-type]
    assert dt_type.process_bind_param(None, None) is None  # type: ignore[arg-type]
    naive = datetime(2026, 1, 1)
    assert dt_type.process_result_value(naive, None) == aware  # type: ignore[arg-type]
    assert dt_type.process_result_value(None, None) is None  # type: ignore[arg-type]
