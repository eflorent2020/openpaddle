"""Usage metering record — written after processing in a short transaction (PROMPT §6).

Failed conversions are recorded with credits = 0 (diagnostics/rate limits, never billed).
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, UTCDateTime, new_uuid, utcnow


class UsageRecord(Base):
    __tablename__ = "usage_records"
    __table_args__ = (Index("ix_usage_records_user_created", "user_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    request_id: Mapped[str] = mapped_column(String(64), unique=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    api_key_id: Mapped[str] = mapped_column(ForeignKey("api_keys.id"))
    status: Mapped[str] = mapped_column(String(16))  # completed | failed
    error_code: Mapped[str | None] = mapped_column(String(40), nullable=True)
    input_format: Mapped[str] = mapped_column(String(10))  # docx | pdf | image
    bytes_in: Mapped[int] = mapped_column(Integer)
    page_count: Mapped[int] = mapped_column(Integer)
    native_pages: Mapped[int] = mapped_column(Integer)
    ocr_pages: Mapped[int] = mapped_column(Integer)
    credits: Mapped[int] = mapped_column(Integer)  # always whole: ceil(...) — PROMPT §1
    language: Mapped[str | None] = mapped_column(String(16), nullable=True)
    processing_time_ms: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)
