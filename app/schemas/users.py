"""Public user/registration schemas."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field

from app.schemas.keys import KeyCreatedResponse, KeyInfo, QuotaStatus


class UserCreate(BaseModel):
    email: str = Field(min_length=3, max_length=320, examples=["dev@example.com"])


class UserResponse(BaseModel):
    id: str
    email: str
    is_active: bool
    monthly_credit_limit: int | None
    created_at: datetime


class RegistrationResponse(BaseModel):
    user: UserResponse
    api_key: KeyCreatedResponse


class MeResponse(BaseModel):
    user: UserResponse
    key: KeyInfo
    quota: QuotaStatus
