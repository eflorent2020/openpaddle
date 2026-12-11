"""Public capabilities schema (GET /v1/capabilities)."""

from __future__ import annotations

from pydantic import BaseModel, Field


class LanguageInfo(BaseModel):
    code: str
    det_model: str
    rec_model: str
    shared_group: str
    note: str = ""


class LimitsInfo(BaseModel):
    max_upload_size_mb: int
    max_pages_native: int
    max_pages_ocr: int
    convert_timeout_seconds: int


class OcrFeatures(BaseModel):
    available: bool = Field(description="False when this server runs without OCR")
    engine: str
    device: str
    tables: bool
    formula: bool
    orientation: bool
    unwarping: bool


class CapabilitiesResponse(BaseModel):
    formats: list[str]
    image_formats: list[str]
    languages: list[LanguageInfo]
    default_language: str
    limits: LimitsInfo
    ocr: OcrFeatures
