"""Input normalization types (D3): both transports become the same InputDocument.

HTTP parsing (multipart/base64, streaming limits) lands in Phase 6; the internal
ConvertOptions dataclass is the library-level contract the service consumes. The
public Pydantic ConvertOptions (API boundary) maps onto it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class InputDocument:
    data: bytes
    declared_name: str | None = None

    @property
    def size(self) -> int:
        return len(self.data)


@dataclass(frozen=True)
class ConvertOptions:
    language: str | None = None  # None -> settings.ocr_default_language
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
    text_rec_score_thresh: float | None = None
