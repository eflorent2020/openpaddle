"""Public conversion schemas (PROMPT §5 / ARCHITECTURE §9.2)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.documents.ingest import ConvertOptions


class ConvertOptionsPublic(BaseModel):
    """All optional; unknown fields rejected (422 INVALID_OPTIONS at the route)."""

    model_config = ConfigDict(extra="forbid")

    language: str | None = Field(default=None, max_length=32, examples=["fr"])
    pdf_mode: Literal["auto", "text", "ocr"] = "auto"
    images: Literal["none", "reference", "embed"] = "reference"
    ocr_embedded_images: bool = False
    include_headers_footers: bool = False
    page_markers: bool = False
    html_allowed: bool = True
    use_doc_orientation_classify: bool | None = None
    use_doc_unwarping: bool | None = None
    use_table_recognition: bool | None = None
    use_formula_recognition: bool | None = None
    text_rec_score_thresh: float | None = Field(default=None, ge=0.0, le=1.0)

    def to_internal(self) -> ConvertOptions:
        return ConvertOptions(
            language=self.language,
            pdf_mode=self.pdf_mode,
            images=self.images,
            ocr_embedded_images=self.ocr_embedded_images,
            include_headers_footers=self.include_headers_footers,
            page_markers=self.page_markers,
            html_allowed=self.html_allowed,
            use_doc_orientation_classify=self.use_doc_orientation_classify,
            use_doc_unwarping=self.use_doc_unwarping,
            use_table_recognition=self.use_table_recognition,
            use_formula_recognition=self.use_formula_recognition,
            text_rec_score_thresh=self.text_rec_score_thresh,
        )


class JsonFilePayload(BaseModel):
    content: str = Field(description="Strict base64 of the file bytes (no data: URI prefix).")
    filename: str | None = Field(default=None, max_length=1024)


class JsonConvertRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    file: JsonFilePayload
    # options validated separately so unknown fields map to INVALID_OPTIONS, not INVALID_REQUEST
    options: dict[str, object] = Field(default_factory=dict)


class DocumentInfo(BaseModel):
    filename: str | None
    format: Literal["docx", "doc", "docm", "odt", "pdf", "image"]
    page_count: int
    language: str | None


class PageInfoSchema(BaseModel):
    page_number: int
    method: Literal["text", "ocr"]
    width: int
    height: int
    mean_confidence: float | None = None


class AssetInfo(BaseModel):
    id: str
    format: str
    encoding: Literal["base64"] = "base64"
    data: str
    page_number: int | None = None


class WarningInfo(BaseModel):
    code: str
    message: str
    page_number: int | None = None


class UsageInfo(BaseModel):
    native_pages: int
    ocr_pages: int
    credits: int
    processing_time_ms: int


class ConvertResponse(BaseModel):
    id: str
    status: Literal["completed"] = "completed"
    created_at: datetime
    document: DocumentInfo
    markdown: str
    pages: list[PageInfoSchema] = Field(default_factory=list)
    assets: list[AssetInfo] = Field(default_factory=list)
    warnings: list[WarningInfo] = Field(default_factory=list)
    usage: UsageInfo
