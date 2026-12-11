"""PDF page classifier: text vs OCR per page (ARCHITECTURE §5.2 revised, PROMPT §3.2).

Cheap pypdfium2-only pass (no pdfplumber): textpage chars + page image objects.
Rules C1-C4 (thresholds configurable, unit-tested); decisions recorded per page.
Also owns opening (encryption check) and page limits — enforced BEFORE heavy work.

Design notes (ARCHITECTURE §5.2):
- Few but clean chars with no significant image (title/cover pages) -> native.
- Blank page (0 chars, no image) -> native, empty.
- `(cid:NN)` is a pdfminer artifact, never pypdfium2 text -> not a classifier input;
  the pdfplumber pass on native pages raises TEXT_LAYER_GARBLED instead.
- Known blind spots: vector-path text (0 chars, no image -> native/empty); wrong-but-
  plausible ToUnicode maps. `pdf_mode=ocr` is the override.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from typing import Literal

import pypdfium2 as pdfium

from app.core.config import Settings
from app.core.exceptions import AppError

PdfMode = Literal["auto", "text", "ocr"]

_NUMBER_CHARS = set("0123456789.,:/%-+()€$£¥₹₽")
# Punctuation allowed *inside* a word/code token: compounds and elisions (porte-monnaie,
# l'été), codes (AB-1234-X, v2.1, R&D, km/h), e-mails and plain URLs (a@b.fr,
# https://x.y/z). Not `#$%=?~`: symbols *inside* a token are what noise looks like (a#3$).
_INNER_PUNCT = set("'’-./&_+:@")
_PUNCT_STRIP = ' \t\n\r!"#$%&()*+,./:;<=>?@[\\]^_`{|}~«»„“”‘’–—…'


@dataclass(frozen=True)
class PdfOptions:
    """Defaults mirror app.core.config.Settings (a test keeps them equal); in the app the
    options come from Settings via `from_settings`."""

    pdf_mode: PdfMode = "auto"
    max_pages_native: int = 100
    max_pages_ocr: int = 5  # R21 (approved)
    min_chars: int = 50  # C1/C3
    image_min_coverage: float = 0.10  # C1
    garbage_ratio: float = 0.10  # C2
    min_valid_token_ratio: float = 0.50  # C3
    image_coverage: float = 0.80  # C4
    image_max_chars: int = 200  # C4
    raster_dpi: int = 200
    raster_max_pixels: int = 25_000_000

    @classmethod
    def from_settings(cls, settings: Settings, pdf_mode: PdfMode = "auto") -> PdfOptions:
        return cls(
            pdf_mode=pdf_mode,
            max_pages_native=settings.max_pages_native,
            max_pages_ocr=settings.max_pages_ocr,
            min_chars=settings.pdf_ocr_min_chars,
            image_min_coverage=settings.pdf_ocr_image_min_coverage,
            garbage_ratio=settings.pdf_ocr_garbage_ratio,
            min_valid_token_ratio=settings.pdf_ocr_min_valid_token_ratio,
            image_coverage=settings.pdf_ocr_image_coverage,
            image_max_chars=settings.pdf_ocr_image_max_chars,
            raster_dpi=settings.pdf_raster_dpi,
            raster_max_pixels=settings.pdf_raster_max_pixels,
        )


@dataclass(frozen=True)
class PageDecision:
    page_number: int  # 1-based
    method: Literal["text", "ocr"]
    reason: str
    width_pt: float
    height_pt: float
    char_count: int
    auto_method: Literal["text", "ocr"] = "text"  # decision before forced-mode override


@dataclass(frozen=True)
class PdfClassification:
    pages: list[PageDecision]
    title: str | None = None

    @property
    def page_count(self) -> int:
        return len(self.pages)

    @property
    def ocr_page_numbers(self) -> list[int]:
        return [p.page_number for p in self.pages if p.method == "ocr"]


def open_pdf(data: bytes) -> pdfium.PdfDocument:
    """Open with an empty password; distinguish encryption from corruption."""
    try:
        return pdfium.PdfDocument(data, password="")
    except pdfium.PdfiumError as exc:
        if getattr(exc, "err_code", None) == pdfium.raw.FPDF_ERR_PASSWORD:
            raise AppError("PDF_ENCRYPTED", "PDF is password-protected.") from exc
        raise AppError("INVALID_FILE", "Corrupted or unreadable PDF.") from exc


def printable_chars(text: str) -> int:
    return sum(1 for ch in text if not ch.isspace())


def _is_bad_char(ch: str) -> bool:
    if ch in "\t\n\r":
        return False
    if ch == "\ufffd" or ch == "\x00":
        return True
    code = ord(ch)
    if 0xE000 <= code <= 0xF8FF:  # BMP Private Use Area
        return True
    if 0xF0000 <= code <= 0xFFFFD or 0x100000 <= code <= 0x10FFFD:  # planes 15-16 PUA
        return True
    return unicodedata.category(ch) in ("Cc", "Cf", "Co", "Cs")


def garbage_ratio(text: str) -> float:
    chars = printable_chars(text)
    if chars == 0:
        return 0.0
    bad = sum(1 for ch in text if _is_bad_char(ch))
    return bad / chars


def _is_letter(ch: str) -> bool:
    """Letters *and combining marks*: Thai vowel signs, Devanagari matras, Arabic harakat
    and Hebrew niqqud are category M*, so str.isalpha() alone rejects whole scripts."""
    return unicodedata.category(ch)[0] in ("L", "M")


def _valid_token(token: str) -> bool:
    """Word-like, number-like or code-like. Noise is a token made mostly of symbols
    (`a#3$`, `%&*!`): what C3 is meant to catch."""
    stripped = token.strip(_PUNCT_STRIP)
    if not stripped:
        return False
    if all(ch.isdigit() or ch in _NUMBER_CHARS for ch in stripped):
        return any(ch.isdigit() for ch in stripped)  # number-like: 12,50 €  15/03/2026
    if not all(_is_letter(ch) or ch.isdigit() or ch in _INNER_PUNCT for ch in stripped):
        return False
    alnum = sum(1 for ch in stripped if _is_letter(ch) or ch.isdigit())
    return alnum >= 0.6 * len(stripped)  # word-like (été, नमस्ते) or code-like (AB-1234-X)


def valid_token_ratio(text: str) -> float:
    tokens = text.split()
    if not tokens:
        return 0.0
    return sum(1 for t in tokens if _valid_token(t)) / len(tokens)


def image_coverages(page: pdfium.PdfPage, width: float, height: float) -> list[float]:
    page_area = width * height
    if page_area <= 0:
        return []
    coverages: list[float] = []
    for obj in page.get_objects(filter=(pdfium.raw.FPDF_PAGEOBJ_IMAGE,)):
        left, bottom, right, top = obj.get_bounds()
        area = max(0.0, right - left) * max(0.0, top - bottom)
        coverages.append(min(1.0, area / page_area))
    return coverages


def classify_pdf(data: bytes, options: PdfOptions | None = None) -> PdfClassification:
    opts = options if options is not None else PdfOptions()
    pdf = open_pdf(data)
    try:
        page_count = len(pdf)
        if page_count > opts.max_pages_native:
            raise AppError(
                "DOCUMENT_TOO_MANY_PAGES",
                f"Document has {page_count} pages (limit {opts.max_pages_native}).",
                details={"page_count": page_count, "limit": opts.max_pages_native},
            )
        title = pdf.get_metadata_value("Title") or None
        decisions: list[PageDecision] = []
        for index in range(page_count):
            try:
                page = pdf[index]
                width, height = page.get_size()
                text = page.get_textpage().get_text_range()
            except pdfium.PdfiumError as exc:
                raise AppError("INVALID_FILE", f"Page {index + 1} could not be read.") from exc
            n_chars = printable_chars(text)
            coverages = image_coverages(page, width, height)
            total_coverage = min(1.0, sum(coverages))
            max_coverage = max(coverages, default=0.0)

            auto_method: Literal["text", "ocr"] = "text"
            reason = "text_layer"
            if n_chars < opts.min_chars and total_coverage >= opts.image_min_coverage:
                auto_method, reason = "ocr", "few_chars_and_image"  # C1
            elif n_chars >= 20 and garbage_ratio(text) > opts.garbage_ratio:
                auto_method, reason = "ocr", "garbled"  # C2
            elif n_chars >= opts.min_chars and valid_token_ratio(text) < opts.min_valid_token_ratio:
                auto_method, reason = "ocr", "noise_tokens"  # C3
            elif max_coverage >= opts.image_coverage and n_chars < opts.image_max_chars:
                auto_method, reason = "ocr", "full_page_image"  # C4

            if opts.pdf_mode == "ocr":
                method: Literal["text", "ocr"] = "ocr"
                reason = "forced_ocr"
            elif opts.pdf_mode == "text":
                method = "text"
                reason = "forced_text"
            else:
                method = auto_method
            decisions.append(
                PageDecision(
                    page_number=index + 1,
                    method=method,
                    reason=reason,
                    width_pt=width,
                    height_pt=height,
                    char_count=n_chars,
                    auto_method=auto_method,
                )
            )
        ocr_pages = [d.page_number for d in decisions if d.method == "ocr"]
        if len(ocr_pages) > opts.max_pages_ocr:
            raise AppError(
                "DOCUMENT_TOO_MANY_PAGES",
                f"{len(ocr_pages)} pages need OCR (limit {opts.max_pages_ocr}).",
                details={"ocr_pages": len(ocr_pages), "limit": opts.max_pages_ocr},
            )
        return PdfClassification(pages=decisions, title=title)
    finally:
        pdf.close()
