from __future__ import annotations

import pytest

from app.core.exceptions import AppError
from app.documents import ir
from app.documents.markdown.renderer import RenderOptions, render
from app.documents.pdf.classifier import PdfOptions
from app.documents.pdf.text_extractor import extract_pdf
from tests.fixtures.pdf_builders import (
    NATIVE_BUILDERS,
    build_pdf_blank,
    build_pdf_encrypted,
    build_pdf_headings,
    build_pdf_mixed,
    build_pdf_scanned,
    build_pdf_symbol_garbled,
)


def test_determinism_all_fixtures() -> None:
    for name, builder in NATIVE_BUILDERS.items():
        data = builder()
        a = render(extract_pdf(data).document).markdown
        b = render(extract_pdf(data).document).markdown
        assert a == b, name


def test_mixed_hybrid_pages() -> None:
    result = extract_pdf(build_pdf_mixed(), filename="mix.pdf")
    assert result.ocr_pages == [2]
    pages = result.document.pages
    assert [p.method for p in pages] == ["text", "ocr"]
    assert pages[0].width == 595 and pages[0].height == 842  # points
    assert pages[1].width == 1654 and pages[1].height == 2339  # raster pixels @200dpi
    assert result.document.metadata.page_count == 2
    assert result.document.metadata.format == "pdf"


def test_unmapped_glyphs_repaired_from_pdfium_stays_native() -> None:
    # pdfminer reads the Helvetica bullets as (cid:127); pdfium reads "•": repaired, nothing garbled left
    result = extract_pdf(build_pdf_symbol_garbled())
    assert result.ocr_pages == []
    assert ir.TEXT_LAYER_GARBLED not in [w.code for w in result.document.warnings]
    text = render(result.document).markdown
    assert "Premier point" in text and "(cid:" not in text and "\ufffd" not in text


def test_forced_text_on_scanned_warns() -> None:
    result = extract_pdf(build_pdf_scanned(), options=PdfOptions(pdf_mode="text"))
    assert result.ocr_pages == []
    assert result.document.pages[0].method == "text"
    assert ir.TEXT_LAYER_GARBLED in [w.code for w in result.document.warnings]


def test_forced_ocr_on_text() -> None:
    result = extract_pdf(build_pdf_headings(), options=PdfOptions(pdf_mode="ocr"))
    assert result.ocr_pages == [1]
    assert result.document.blocks == []


def test_blank_page_native_empty() -> None:
    result = extract_pdf(build_pdf_blank())
    assert result.document.pages[0].method == "text"
    assert result.document.blocks == []
    assert render(result.document).markdown == ""


def test_headers_footers_removed_and_blocks_kept() -> None:
    from tests.fixtures.pdf_builders import build_pdf_header_footer

    result = extract_pdf(build_pdf_header_footer())
    kinds = [type(b).__name__ for b in result.document.blocks]
    assert "Header" in kinds and "Footer" in kinds
    markdown = render(result.document).markdown
    assert "Confidentiel" not in markdown
    included = render(result.document, RenderOptions(include_headers_footers=True)).markdown
    assert "Société Exemple - Confidentiel" in included
    assert "Document interne" in included


def test_encrypted_rejected() -> None:
    with pytest.raises(AppError) as exc:
        extract_pdf(build_pdf_encrypted("secret"))
    assert exc.value.code == "PDF_ENCRYPTED"


def test_page_limits() -> None:
    with pytest.raises(AppError) as exc:
        extract_pdf(build_pdf_mixed(), options=PdfOptions(max_pages_native=1))
    assert exc.value.code == "DOCUMENT_TOO_MANY_PAGES"
    with pytest.raises(AppError) as exc:
        extract_pdf(build_pdf_mixed(), options=PdfOptions(max_pages_ocr=0))
    assert exc.value.code == "DOCUMENT_TOO_MANY_PAGES"


def test_heading_levels_document_wide() -> None:
    result = extract_pdf(build_pdf_headings())
    levels = [b.level for b in result.document.blocks if isinstance(b, ir.Heading)]
    assert levels == [1, 2, 3]
    hints = [b.size_hint for b in result.document.blocks if isinstance(b, ir.Heading)]
    assert hints == [24.0, 16.0, 13.0]


def test_bold_header_table_is_gfm() -> None:
    from tests.fixtures.pdf_builders import build_pdf_table_bold_header

    result = extract_pdf(build_pdf_table_bold_header())
    table = next(b for b in result.document.blocks if isinstance(b, ir.Table))
    assert all(c.is_header for c in table.rows[0])
    markdown = render(result.document).markdown
    assert "| Région | Ventes |" in markdown
