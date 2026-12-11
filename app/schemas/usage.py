"""Public usage-reporting schemas (GET /v1/usage)."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field


class UsageTotals(BaseModel):
    requests: int
    completed: int
    failed: int
    credits: int
    native_pages: int
    ocr_pages: int
    bytes_in: int


class MonthUsage(BaseModel):
    month: str = Field(description="UTC month, YYYY-MM")
    credits_used: int
    monthly_credit_limit: int = Field(description="0 = unlimited")
    credits_remaining: int | None = Field(description="None when unlimited")


class DayUsage(BaseModel):
    date: str
    requests: int
    credits: int


class UsageRecordInfo(BaseModel):
    request_id: str
    status: str
    error_code: str | None
    input_format: str
    bytes_in: int
    page_count: int
    native_pages: int
    ocr_pages: int
    credits: int
    language: str | None
    processing_time_ms: int
    created_at: datetime


class RecentRequests(BaseModel):
    items: list[UsageRecordInfo]
    total: int
    limit: int
    offset: int


class UsageResponse(BaseModel):
    totals: UsageTotals
    month: MonthUsage
    per_day: list[DayUsage]
    recent_requests: RecentRequests
