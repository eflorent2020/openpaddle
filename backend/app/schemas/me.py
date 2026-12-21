"""Identity and quota returned by GET /v1/me (identity comes from the e-actes token)."""

from __future__ import annotations

from pydantic import BaseModel, Field


class QuotaStatus(BaseModel):
    monthly_credit_limit: int = Field(description="0 = unlimited")
    credits_used_this_month: int
    credits_remaining: int | None = Field(description="None when unlimited")


class MeResponse(BaseModel):
    sub: str = Field(description="e-actes user UUID (the token's subject)")
    sid: str = Field(description="device (grant) id the token was issued to")
    quota: QuotaStatus
