"""ConversionService orchestrator (PROMPT §2): pure, synchronous, no HTTP/DB knowledge.

detect -> extract (native) -> OCR lease for OCR pages (one at a time, bounded memory)
-> hybrid assembly in page order -> document-wide heading ranking -> render.
Routers (Phase 6) run convert() off the event loop; usage/quota land in Phase 7.

Time budget (ARCHITECTURE §6.2): native extraction checks the request deadline
(CONVERT_TIMEOUT_SECONDS from request start) between pages; the OCR part is bounded by
the lease deadline (same value, restarted at lease grant so queue wait never burns OCR
budget), which the pool enforces by killing the leased worker.

Concurrency: CPU-bound native work (extraction, rasterizing, image decoding, rendering)
takes one of NATIVE_MAX_CONCURRENCY slots; waiting for a lease and OCR itself never hold
one, so OCR traffic cannot starve DOCX/text-PDF requests (and vice versa).
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from typing import Literal

from app.core.config import Settings
from app.core.exceptions import AppError
from app.documents import ir
from app.documents.detect import detect_format
from app.documents.docx.extractor import DocxExtractOptions, extract_docx
from app.documents.headings import assign_heading_levels
from app.documents.image_extractor import (
    image_format,
    image_size,
    prepare_image_pages,
    prepare_single,
)
from app.documents.ingest import ConvertOptions, InputDocument
from app.documents.legacy_doc import convert_to_docx
from app.documents.macros import strip_macros
from app.documents.markdown.renderer import RenderOptions, render
from app.documents.pdf.classifier import PdfOptions
from app.documents.pdf.rasterizer import rasterize_page
from app.documents.pdf.text_extractor import extract_pdf
from app.documents.safety import ZipLimits
from app.engines.base import OcrEngine, OcrLease, OcrPageOptions, OcrPageResult
from app.engines.paddle import languages

# Embedded DOCX images smaller than this are icons, bullets or logos: not worth an OCR
# page (and they would eat the MAX_PAGES_OCR budget).
MIN_OCR_IMAGE_SIDE = 48
MIN_OCR_IMAGE_PIXELS = 20_000


# Quota pre-check hook (PROMPT §7): called with (native_pages, ocr_pages) estimates
# after classification/parsing, BEFORE any OCR lease; raises USAGE_LIMIT_EXCEEDED.
QuotaCheck = Callable[[int, int], None]


@dataclass
class ConversionResult:
    markdown: str
    format: str
    filename: str | None
    page_count: int
    native_pages: int
    ocr_pages: int
    pages: list[ir.PageInfo] = field(default_factory=list)
    assets: list[ir.Asset] = field(default_factory=list)
    warnings: list[ir.ConversionWarning] = field(default_factory=list)
    language: str | None = None
    processing_time_ms: int = 0


# .doc/.odt converted by LibreOffice: the first warning of the response says so
_CONVERTED_NOTES: dict[str, tuple[str, str]] = {
    "doc": (
        ir.LEGACY_DOC_CONVERTED,
        "Legacy Word .doc converted to DOCX before extraction; rare layout features may differ.",
    ),
    "odt": (
        ir.ODT_CONVERTED,
        "OpenDocument .odt converted to DOCX before extraction; rare layout features may differ.",
    ),
}


class ConversionService:
    def __init__(self, engine: OcrEngine | None, settings: Settings) -> None:
        """`engine` None = OCR disabled (OCR_ENGINE=none): native-only service."""
        self._engine = engine
        self._settings = settings
        self._native_slots = threading.BoundedSemaphore(settings.native_max_concurrency)

    def _native(self) -> AbstractContextManager[bool]:
        """One native-work slot (blocking; callers run in worker threads)."""
        return self._native_slots

    # ---- option validation ----
    def _language(self, options: ConvertOptions) -> str:
        language = languages.normalize(options.language or self._settings.ocr_default_language)
        if language not in self._settings.ocr_languages or not languages.is_supported(language):
            raise AppError("UNSUPPORTED_LANGUAGE", f"Unsupported language: {language}.")
        return language

    def _validate_engine_options(self, options: ConvertOptions) -> None:
        s = self._settings
        pairs = [
            (
                options.use_doc_orientation_classify,
                s.ocr_enable_orientation,
                "use_doc_orientation_classify",
            ),
            (options.use_doc_unwarping, s.ocr_enable_unwarping, "use_doc_unwarping"),
            (options.use_table_recognition, s.ocr_enable_tables, "use_table_recognition"),
            (options.use_formula_recognition, s.ocr_enable_formula, "use_formula_recognition"),
        ]
        for requested, enabled, name in pairs:
            if requested is True and not enabled:
                raise AppError("INVALID_OPTIONS", f"{name} is disabled on this server.")
        if (
            options.text_rec_score_thresh is not None
            and not 0.0 <= options.text_rec_score_thresh <= 1.0
        ):
            raise AppError("INVALID_OPTIONS", "text_rec_score_thresh must be within [0, 1].")

    def _page_options(
        self, options: ConvertOptions, language: str, page: int, dpi: int
    ) -> OcrPageOptions:
        return OcrPageOptions(
            language=language,
            page_number=page,
            dpi=dpi,
            use_doc_orientation_classify=options.use_doc_orientation_classify,
            use_doc_unwarping=options.use_doc_unwarping,
            use_table_recognition=options.use_table_recognition,
            use_formula_recognition=options.use_formula_recognition,
            text_rec_score_thresh=options.text_rec_score_thresh,
        )

    def _confidence_warning(
        self, warnings: list[ir.ConversionWarning], result: OcrPageResult, page: int | None
    ) -> None:
        """OCR_LOW_CONFIDENCE when the page's mean line confidence is below the threshold
        (engine-agnostic; None = no lines = nothing to judge)."""
        threshold = self._settings.ocr_low_confidence_threshold
        confidence = result.mean_confidence
        if confidence is None or confidence >= threshold:
            return
        where = f"Page {page}" if page is not None else "An embedded image"
        warnings.append(
            ir.ConversionWarning(
                ir.OCR_LOW_CONFIDENCE,
                f"{where}: mean OCR confidence {confidence:.2f} (below {threshold:.2f}). "
                "Uncertain lines are kept (some may be noise from backgrounds or patterns); "
                "review the text.",
                page_number=page,
            )
        )

    def _acquire(self, pages: int) -> OcrLease:
        if self._engine is None:
            raise AppError(
                "INVALID_OPTIONS", "This document needs OCR, which is disabled on this server."
            )
        return self._engine.acquire_lease(pages)

    # ---- main entry ----
    def convert(
        self,
        document: InputDocument,
        options: ConvertOptions | None = None,
        quota_check: QuotaCheck | None = None,
    ) -> ConversionResult:
        opts = options if options is not None else ConvertOptions()
        started = time.monotonic()
        deadline = started + self._settings.convert_timeout_seconds
        language = self._language(opts)
        self._validate_engine_options(opts)
        fmt = detect_format(document.data)

        if fmt == "docx":
            result = self._convert_docx(document, opts, language, quota_check)
        elif fmt in ("doc", "odt"):
            result = self._convert_via_libreoffice(fmt, document, opts, language, quota_check)
        elif fmt == "docm":
            result = self._convert_docm(document, opts, language, quota_check)
        elif fmt == "pdf":
            result = self._convert_pdf(document, opts, language, deadline, quota_check)
        else:
            result = self._convert_image(document, opts, language, quota_check)

        result.processing_time_ms = int((time.monotonic() - started) * 1000)
        return result

    # ---- DOCX ----
    def _ocr_candidates(self, doc: ir.Document) -> list[ir.Asset]:
        """Embedded images worth OCR: accepted format, readable, not icon-sized.
        Skipped ones are reported once (IMAGE_FORMAT_FALLBACK); never a hard failure."""
        referenced = {image.asset_id for image in _iter_images(doc.blocks)}
        candidates: list[ir.Asset] = []
        skipped = 0
        for asset in doc.assets:
            if asset.id not in referenced:
                continue
            size = image_size(asset.data) if image_format(asset.data) else None
            if size is None:
                skipped += 1
                continue
            width, height = size
            if min(width, height) < MIN_OCR_IMAGE_SIDE or width * height < MIN_OCR_IMAGE_PIXELS:
                continue  # icon/bullet/logo: silently left as an image
            candidates.append(asset)
        if skipped:
            doc.warnings.append(
                ir.ConversionWarning(
                    ir.IMAGE_FORMAT_FALLBACK,
                    f"{skipped} embedded image(s) not OCR'd (unsupported or unreadable format).",
                )
            )
        return candidates

    def _convert_docx(
        self,
        document: InputDocument,
        opts: ConvertOptions,
        language: str,
        quota_check: QuotaCheck | None = None,
    ) -> ConversionResult:
        s = self._settings
        with self._native():
            doc = extract_docx(
                document.data,
                filename=document.declared_name,
                options=DocxExtractOptions(
                    zip_limits=ZipLimits(
                        max_entries=s.zip_max_entries,
                        max_total_uncompressed_bytes=s.zip_max_total_uncompressed_mb * 1024 * 1024,
                        max_compression_ratio=s.zip_max_compression_ratio,
                    ),
                    words_per_page=s.docx_words_per_page,
                ),
            )
        native_pages = doc.metadata.page_count
        ocr_pages = 0
        candidates = self._ocr_candidates(doc) if opts.ocr_embedded_images else []
        if quota_check is not None:
            quota_check(native_pages, len(candidates))
        if candidates:
            ocr_pages = len(candidates)
            if ocr_pages > s.max_pages_ocr:
                raise AppError(
                    "DOCUMENT_TOO_MANY_PAGES",
                    f"{ocr_pages} embedded images need OCR (limit {s.max_pages_ocr}).",
                    details={"ocr_pages": ocr_pages, "limit": s.max_pages_ocr},
                )
            images_by_asset: dict[str, list[ir.Image]] = {}
            for image in _iter_images(doc.blocks):
                images_by_asset.setdefault(image.asset_id, []).append(image)
            lease = self._acquire(ocr_pages)
            try:
                for asset in candidates:
                    try:
                        with self._native():
                            prepared = prepare_single(asset.data, s.max_image_pixels)
                    except AppError:
                        doc.warnings.append(
                            ir.ConversionWarning(
                                ir.IMAGE_FORMAT_FALLBACK,
                                "An embedded image could not be decoded; not OCR'd.",
                            )
                        )
                        continue
                    page_opts = self._page_options(opts, language, 1, prepared.dpi)
                    result = lease.run_page(prepared.png, page_opts)
                    self._confidence_warning(doc.warnings, result, None)
                    text = _blocks_text(result.blocks)
                    if text:
                        for image in images_by_asset.get(asset.id, []):
                            image.ocr_text = text
                    doc.warnings.extend(result.warnings)
            finally:
                lease.release()
        return self._finish(
            doc, opts, "docx", document.declared_name, native_pages, ocr_pages, language
        )

    # ---- .doc / .odt (LibreOffice) and .docm (macros stripped) -> the DOCX path ----
    def _convert_via_libreoffice(
        self,
        kind: Literal["doc", "odt"],
        document: InputDocument,
        opts: ConvertOptions,
        language: str,
        quota_check: QuotaCheck | None = None,
    ) -> ConversionResult:
        """.doc/.odt -> DOCX (LibreOffice, boxed) -> the regular DOCX path, reported as such."""
        s = self._settings
        if not s.legacy_doc_enabled:
            raise AppError("UNSUPPORTED_FORMAT", f".{kind} files are not supported on this server.")
        with self._native():
            docx = convert_to_docx(
                document.data,
                kind,
                binary=s.legacy_doc_soffice,
                timeout_seconds=s.legacy_doc_timeout_seconds,
            )
        result = self._convert_docx(
            InputDocument(docx, document.declared_name), opts, language, quota_check
        )
        result.format = kind
        code, message = _CONVERTED_NOTES[kind]
        result.warnings.insert(0, ir.ConversionWarning(code, message))
        return result

    def _convert_docm(
        self,
        document: InputDocument,
        opts: ConvertOptions,
        language: str,
        quota_check: QuotaCheck | None = None,
    ) -> ConversionResult:
        """.docm -> macro parts removed (never run) -> the regular DOCX path."""
        s = self._settings
        limits = ZipLimits(
            max_entries=s.zip_max_entries,
            max_total_uncompressed_bytes=s.zip_max_total_uncompressed_mb * 1024 * 1024,
            max_compression_ratio=s.zip_max_compression_ratio,
        )
        with self._native():
            docx = strip_macros(document.data, limits)
        result = self._convert_docx(
            InputDocument(docx, document.declared_name), opts, language, quota_check
        )
        result.format = "docm"
        result.warnings.insert(
            0,
            ir.ConversionWarning(
                ir.MACROS_REMOVED,
                "Macro-enabled document: its macros were removed without being run.",
            ),
        )
        return result

    # ---- PDF ----
    def _convert_pdf(
        self,
        document: InputDocument,
        opts: ConvertOptions,
        language: str,
        deadline: float,
        quota_check: QuotaCheck | None = None,
    ) -> ConversionResult:
        pdf_opts = PdfOptions.from_settings(self._settings, pdf_mode=opts.pdf_mode)
        with self._native():
            extracted = extract_pdf(
                document.data, filename=document.declared_name, options=pdf_opts, deadline=deadline
            )
        doc = extracted.document
        ocr_numbers = extracted.ocr_pages
        native_pages = len(doc.pages) - len(ocr_numbers)
        if quota_check is not None:
            quota_check(native_pages, len(ocr_numbers))
        if ocr_numbers:
            if self._engine is None:
                self._acquire(len(ocr_numbers))  # raises: OCR disabled
            info_by_number = {info.page_number: info for info in doc.pages}
            # rasterize the first page before taking a worker, so it never idles on it
            with self._native():
                first = rasterize_page(document.data, ocr_numbers[0], pdf_opts)
            lease = self._acquire(len(ocr_numbers))
            try:
                for index, number in enumerate(ocr_numbers):
                    if index == 0:
                        raster = first
                    else:
                        with self._native():
                            raster = rasterize_page(document.data, number, pdf_opts)
                    png, _width, _height, dpi = raster
                    if dpi < pdf_opts.raster_dpi:
                        doc.warnings.append(
                            ir.ConversionWarning(
                                ir.IMAGE_FORMAT_FALLBACK,
                                f"Page {number} rasterized at {dpi} DPI (pixel budget).",
                                page_number=number,
                            )
                        )
                    page_opts = self._page_options(opts, language, number, dpi)
                    result = lease.run_page(png, page_opts)
                    self._confidence_warning(doc.warnings, result, number)
                    doc.blocks.extend(result.blocks)
                    doc.assets.extend(result.assets)
                    doc.warnings.extend(result.warnings)
                    if number in info_by_number:
                        info_by_number[number].mean_confidence = result.mean_confidence
            finally:
                lease.release()
        doc.blocks = _order_blocks(doc.blocks)
        _renumber_assets(doc)
        assign_heading_levels(doc)
        return self._finish(
            doc, opts, "pdf", document.declared_name, native_pages, len(ocr_numbers), language
        )

    # ---- images ----
    def _convert_image(
        self,
        document: InputDocument,
        opts: ConvertOptions,
        language: str,
        quota_check: QuotaCheck | None = None,
    ) -> ConversionResult:
        s = self._settings
        if self._engine is None:
            self._acquire(1)  # raises: OCR disabled, before any decoding
        # frame count is checked against MAX_PAGES_OCR before any pixel is decoded
        with self._native():
            prepared = prepare_image_pages(document.data, s.max_image_pixels, s.max_pages_ocr)
        if quota_check is not None:
            quota_check(0, len(prepared))
        lease = self._acquire(len(prepared))
        blocks: list[ir.Block] = []
        assets: list[ir.Asset] = []
        warnings: list[ir.ConversionWarning] = []
        pages: list[ir.PageInfo] = []
        try:
            for page in prepared:
                page_opts = self._page_options(opts, language, page.page_number, page.dpi)
                result = lease.run_page(page.png, page_opts)
                self._confidence_warning(warnings, result, page.page_number)
                blocks.extend(result.blocks)
                assets.extend(result.assets)
                warnings.extend(result.warnings)
                pages.append(
                    ir.PageInfo(
                        page_number=page.page_number,
                        method="ocr",
                        width=page.width,
                        height=page.height,
                        mean_confidence=result.mean_confidence,
                    )
                )
        finally:
            lease.release()
        doc = ir.Document(
            blocks=_order_blocks(blocks),
            pages=pages,
            metadata=ir.DocMetadata(
                format="image",
                filename=document.declared_name,
                page_count=len(prepared),
                language=language,
            ),
            warnings=warnings,
            assets=assets,
        )
        _renumber_assets(doc)
        assign_heading_levels(doc)
        return self._finish(doc, opts, "image", document.declared_name, 0, len(prepared), language)

    # ---- shared finish ----
    def _finish(
        self,
        doc: ir.Document,
        opts: ConvertOptions,
        fmt: str,
        filename: str | None,
        native_pages: int,
        ocr_pages: int,
        language: str,
    ) -> ConversionResult:
        doc.metadata.language = language if ocr_pages else None
        with self._native():
            rendered = render(
                doc,
                RenderOptions(
                    images=opts.images,
                    html_allowed=opts.html_allowed,
                    page_markers=opts.page_markers,
                    include_headers_footers=opts.include_headers_footers,
                ),
            )
        assets = doc.assets if opts.images == "reference" else []
        return ConversionResult(
            markdown=rendered.markdown,
            format=fmt,
            filename=filename,
            page_count=doc.metadata.page_count,
            native_pages=native_pages,
            ocr_pages=ocr_pages,
            pages=doc.pages,
            assets=assets,
            warnings=doc.warnings + rendered.warnings,
            language=doc.metadata.language,
        )


def _walk(blocks: list[ir.Block]) -> Iterator[ir.Block]:
    """Depth-first over every block, including list items, table cells and containers."""
    for block in blocks:
        yield block
        if isinstance(block, ir.ListBlock):
            for item in block.items:
                yield from _walk(item.blocks)
        elif isinstance(block, ir.Table):
            for row in block.rows:
                for cell in row:
                    yield from _walk(cell.blocks)
        elif isinstance(block, (ir.Quote, ir.Header, ir.Footer, ir.Footnote)):
            yield from _walk(block.blocks)


def _iter_images(blocks: list[ir.Block]) -> Iterator[ir.Image]:
    return (block for block in _walk(blocks) if isinstance(block, ir.Image))


def _inline_text(inlines: list[ir.Inline]) -> str:
    out: list[str] = []
    for node in inlines:
        if isinstance(node, ir.Text):
            out.append(node.text)
        elif isinstance(node, ir.LineBreak):
            out.append("\n")
        elif isinstance(node, ir.Link):
            out.append(_inline_text(node.children))
    return "".join(out)


def _blocks_text(blocks: list[ir.Block]) -> str:
    """Plain text of an OCR result (for an embedded image's ocr_text), line breaks kept."""
    parts: list[str] = []
    for block in blocks:
        if isinstance(block, (ir.Paragraph, ir.Heading)):
            parts.append(_inline_text(block.inlines))
        elif isinstance(block, ir.Image) and block.ocr_text:
            parts.append(block.ocr_text)
        elif isinstance(block, ir.ListBlock):
            for item in block.items:
                parts.append(_blocks_text(item.blocks))
    return "\n".join(p for p in parts if p)


def _order_blocks(blocks: list[ir.Block]) -> list[ir.Block]:
    """Stable page-order assembly: native and OCR blocks keep intra-page order."""

    def key(item: tuple[int, ir.Block]) -> tuple[int, int]:
        index, block = item
        page = block.meta.page_number
        # None-page blocks (headers/footers/footnotes, DOCX body) keep their appended position
        return (page if page is not None else 1 << 30, index)

    return [block for _, block in sorted(enumerate(blocks), key=key)]


def _renumber_assets(doc: ir.Document) -> None:
    """Stable img_### ids in document order (first reference wins)."""
    order: list[str] = []
    known = {asset.id for asset in doc.assets}
    for image in _iter_images(doc.blocks):
        if image.asset_id in known and image.asset_id not in order:
            order.append(image.asset_id)
    unused = [asset.id for asset in doc.assets if asset.id not in order]
    mapping = {old: f"img_{index:03d}" for index, old in enumerate(order + unused, start=1)}
    for asset in doc.assets:
        asset.id = mapping[asset.id]
    for image in _iter_images(doc.blocks):
        image.asset_id = mapping.get(image.asset_id, image.asset_id)
