"""Public API-key schemas — secrets never appear except the one-time creation response."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field


class KeyCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120, examples=["production"])
    expires_at: datetime | None = None


class KeyInfo(BaseModel):
    id: str
    name: str
    key_prefix: str
    is_active: bool
    expires_at: datetime | None
    last_used_at: datetime | None
    revoked_at: datetime | None
    created_at: datetime


class KeyCreatedResponse(KeyInfo):
    key: str = Field(description="Full API key plaintext — shown exactly once, never stored.")


class QuotaStatus(BaseModel):
    monthly_credit_limit: int = Field(description="0 = unlimited")
    credits_used_this_month: int
    credits_remaining: int | None = Field(description="None when unlimited")
