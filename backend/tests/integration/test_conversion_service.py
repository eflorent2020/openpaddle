"""ConversionService tests with the in-process fake engine (no paddle)."""

from __future__ import annotations

import io
import shutil
from pathlib import Path

import pytest
from PIL import Image

from app.core.config import Settings
from app.core.exceptions import AppError
from app.documents.ingest import ConvertOptions, InputDocument
from app.engines.fake import FakeOcrEngine
from app.services.conversion_service import ConversionService
from tests.fixtures.docx_builders import (
    build_images,
    build_images_for_ocr,
    build_runs,
    png_bytes,
)
from tests.fixtures.pdf_builders import (
    build_pdf_headings,
    build_pdf_mixed,
    build_pdf_scanned,
)


@pytest.fixture
def service(settings: Settings) -> ConversionService:
    return ConversionService(FakeOcrEngine(), settings)


def test_docx_native(service: ConversionService) -> None:
    result = service.convert(InputDocument(build_runs(), "runs.docx"))
    assert result.format == "docx"
    assert result.ocr_pages == 0
    assert result.native_pages >= 1
    assert "**gras**" in result.markdown
    assert result.language is None
    assert result.pages == []


def test_pdf_native(service: ConversionService) -> None:
    result = service.convert(InputDocument(build_pdf_headings(), "h.pdf"))
    assert result.format == "pdf"
    assert result.ocr_pages == 0
    assert "# Rapport financier" in result.markdown


def test_pdf_hybrid_page_order(service: ConversionService) -> None:
    result = service.convert(InputDocument(build_pdf_mixed(), "mix.pdf"))
    assert result.ocr_pages == 1 and result.native_pages == 1
    assert [p.method for p in result.pages] == ["text", "ocr"]
    assert result.pages[1].mean_confidence == 0.99
    native_pos = result.markdown.index("Page texte native")
    ocr_pos = result.markdown.index("simulé")
    assert native_pos < ocr_pos  # page order preserved
    assert result.language == "fr"


def test_pdf_scanned_all_ocr(service: ConversionService) -> None:
    result = service.convert(InputDocument(build_pdf_scanned(), "scan.pdf"))
    assert result.ocr_pages == 1 and result.native_pages == 0
    assert "simulé" in result.markdown


def test_image_input(service: ConversionService) -> None:
    result = service.convert(InputDocument(png_bytes((10, 20, 30)), "photo.png"))
    assert result.format == "image"
    assert result.ocr_pages == 1
    assert "simulé" in result.markdown
    assert result.pages[0].method == "ocr"


def tiff_pages(count: int) -> bytes:
    frames = [Image.new("RGB", (12, 10), (i * 60, 90, 120)) for i in range(count)]
    buf = io.BytesIO()
    frames[0].save(buf, format="TIFF", save_all=True, append_images=frames[1:])
    return buf.getvalue()


def test_multipage_tiff(service: ConversionService) -> None:
    result = service.convert(InputDocument(tiff_pages(3), "scan.tiff"))
    assert result.ocr_pages == 3
    assert result.markdown.count("simulé") == 3


def test_docx_embedded_images_ocr(service: ConversionService) -> None:
    result = service.convert(
        InputDocument(build_images_for_ocr(), "img.docx"),
        ConvertOptions(ocr_embedded_images=True, images="none"),
    )
    # body image + table-cell image; the icon is skipped, the GIF is reported
    assert result.ocr_pages == 2
    assert result.markdown.count("simulé") == 2  # ocr_text kept with images=none
    assert result.assets == []
    assert [w.code for w in result.warnings].count("IMAGE_FORMAT_FALLBACK") == 1
    reference = service.convert(
        InputDocument(build_images_for_ocr(), "img.docx"),
        ConvertOptions(ocr_embedded_images=True, images="reference"),
    )
    assert [a.id for a in reference.assets] == ["img_001", "img_002", "img_003", "img_004"]


def test_docx_icons_alone_need_no_ocr(service: ConversionService) -> None:
    result = service.convert(
        InputDocument(build_images(), "icons.docx"), ConvertOptions(ocr_embedded_images=True)
    )
    assert result.ocr_pages == 0  # 8 px images: icons, not OCR pages


def test_embedded_ocr_page_limit(settings: Settings) -> None:
    service = ConversionService(FakeOcrEngine(), settings.model_copy(update={"max_pages_ocr": 1}))
    with pytest.raises(AppError) as exc:
        service.convert(
            InputDocument(build_images_for_ocr(), "img.docx"),
            ConvertOptions(ocr_embedded_images=True),
        )
    assert exc.value.code == "DOCUMENT_TOO_MANY_PAGES"


def test_request_deadline_reaches_native_extraction(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    import time

    import app.services.conversion_service as module

    seen: list[float | None] = []
    real = module.extract_pdf

    def spy(*args, **kwargs):  # type: ignore[no-untyped-def]
        seen.append(kwargs.get("deadline"))
        return real(*args, **kwargs)

    monkeypatch.setattr(module, "extract_pdf", spy)
    service = ConversionService(
        FakeOcrEngine(), settings.model_copy(update={"convert_timeout_seconds": 7})
    )
    before = time.monotonic()
    service.convert(InputDocument(build_pdf_headings()))
    assert seen and seen[0] is not None
    assert before + 6 < seen[0] <= time.monotonic() + 7


def test_ocr_disabled_engine(settings: Settings) -> None:
    service = ConversionService(None, settings)
    assert "Rapport financier" in service.convert(InputDocument(build_pdf_headings())).markdown
    with pytest.raises(AppError) as exc:
        service.convert(InputDocument(build_pdf_scanned()))
    assert exc.value.code == "INVALID_OPTIONS"
    with pytest.raises(AppError):
        service.convert(InputDocument(png_bytes((1, 2, 3))))


def test_language_case_insensitive(service: ConversionService) -> None:
    result = service.convert(InputDocument(png_bytes((1, 2, 3))), ConvertOptions(language="FR"))
    assert result.language == "fr"


def test_language_validation(service: ConversionService) -> None:
    with pytest.raises(AppError) as exc:
        service.convert(InputDocument(png_bytes((1, 2, 3))), ConvertOptions(language="xx"))
    assert exc.value.code == "UNSUPPORTED_LANGUAGE"


def test_disabled_submodule_rejected(service: ConversionService) -> None:
    with pytest.raises(AppError) as exc:
        service.convert(
            InputDocument(png_bytes((1, 2, 3))),
            ConvertOptions(use_formula_recognition=True),
        )
    assert exc.value.code == "INVALID_OPTIONS"


def test_determinism(service: ConversionService) -> None:
    data = InputDocument(build_pdf_mixed(), "mix.pdf")
    a = service.convert(data).markdown
    b = service.convert(data).markdown
    assert a == b


def test_page_markers(service: ConversionService) -> None:
    result = service.convert(
        InputDocument(build_pdf_mixed(), "mix.pdf"), ConvertOptions(page_markers=True)
    )
    assert "<!-- page: 1 -->" in result.markdown
    assert "<!-- page: 2 -->" in result.markdown


def test_processing_time_reported(service: ConversionService) -> None:
    result = service.convert(InputDocument(build_runs(), "runs.docx"))
    assert result.processing_time_ms >= 0


# ---- OCR_LOW_CONFIDENCE (engine-agnostic, emitted by the service)


def test_low_confidence_page_is_flagged(settings: Settings) -> None:
    from app.engines.fake import FakeSpec

    low = ConversionService(FakeOcrEngine(FakeSpec(confidence=0.63)), settings)
    result = low.convert(InputDocument(tiff_pages(2), "scan.tiff"))
    flagged = [w for w in result.warnings if w.code == "OCR_LOW_CONFIDENCE"]
    assert [w.page_number for w in flagged] == [1, 2]
    assert "0.63" in flagged[0].message and "kept" in flagged[0].message
    ok = ConversionService(FakeOcrEngine(FakeSpec(confidence=0.95)), settings)
    assert not any(
        w.code == "OCR_LOW_CONFIDENCE" for w in ok.convert(InputDocument(tiff_pages(1))).warnings
    )
    off = ConversionService(
        FakeOcrEngine(FakeSpec(confidence=0.1)),
        settings.model_copy(update={"ocr_low_confidence_threshold": 0.0}),
    )
    assert not any(
        w.code == "OCR_LOW_CONFIDENCE" for w in off.convert(InputDocument(tiff_pages(1))).warnings
    )


def test_low_confidence_embedded_docx_image(settings: Settings) -> None:
    from app.engines.fake import FakeSpec

    service = ConversionService(FakeOcrEngine(FakeSpec(confidence=0.5)), settings)
    result = service.convert(
        InputDocument(build_images_for_ocr(), "img.docx"), ConvertOptions(ocr_embedded_images=True)
    )
    flagged = [w for w in result.warnings if w.code == "OCR_LOW_CONFIDENCE"]
    assert flagged and flagged[0].page_number is None
    assert flagged[0].message.startswith("An embedded image")


def test_embedded_image_text_keeps_picture_lines() -> None:
    from app.documents import ir
    from app.services.conversion_service import _blocks_text

    meta = ir.BlockMeta(source="ocr", page_number=1)
    blocks: list[ir.Block] = [
        ir.Paragraph(meta=meta, inlines=ir.lines_to_inlines("NOM\nBRICHE")),
        ir.Image(meta=meta, asset_id="img_p1_001", ocr_text="IDFRA<<<\nBRICHE<<FREDERIC"),
    ]
    assert _blocks_text(blocks) == "NOM\nBRICHE\nIDFRA<<<\nBRICHE<<FREDERIC"


@pytest.mark.skipif(shutil.which("soffice") is None, reason="LibreOffice not installed")
def test_legacy_doc_goes_through_the_docx_path(settings: Settings) -> None:
    data = (
        Path(__file__).resolve().parents[1] / "fixtures/real/rapport_libreoffice.doc"
    ).read_bytes()
    result = ConversionService(FakeOcrEngine(), settings).convert(InputDocument(data, "r.doc"))
    assert result.format == "doc"
    assert result.warnings[0].code == "LEGACY_DOC_CONVERTED"
    assert "Rapport" in result.markdown and "12,4" in result.markdown


def test_legacy_doc_disabled_is_rejected(settings: Settings) -> None:
    data = (
        Path(__file__).resolve().parents[1] / "fixtures/real/rapport_libreoffice.doc"
    ).read_bytes()
    off = settings.model_copy(update={"legacy_doc_enabled": False})
    with pytest.raises(AppError) as exc:
        ConversionService(FakeOcrEngine(), off).convert(InputDocument(data, "r.doc"))
    assert exc.value.code == "UNSUPPORTED_FORMAT"


REAL = Path(__file__).resolve().parents[1] / "fixtures" / "real"


@pytest.mark.skipif(shutil.which("soffice") is None, reason="LibreOffice not installed")
def test_odt_goes_through_the_docx_path(settings: Settings) -> None:
    data = (REAL / "rapport_libreoffice.odt").read_bytes()
    result = ConversionService(FakeOcrEngine(), settings).convert(InputDocument(data, "r.odt"))
    assert result.format == "odt"
    assert result.warnings[0].code == "ODT_CONVERTED"
    assert "Rapport" in result.markdown and "12,4" in result.markdown


def test_docm_macros_are_stripped_not_run(settings: Settings) -> None:
    import io
    import zipfile

    from app.documents.macros import strip_macros
    from app.documents.safety import check_docx_package

    data = (REAL / "rapport_macro.docm").read_bytes()
    result = ConversionService(FakeOcrEngine(), settings).convert(InputDocument(data, "r.docm"))
    assert result.format == "docm"
    assert result.warnings[0].code == "MACROS_REMOVED"
    plain = ConversionService(FakeOcrEngine(), settings).convert(
        InputDocument((REAL / "rapport_libreoffice.docx").read_bytes(), "r.docx")
    )
    assert result.markdown == plain.markdown  # same content as the macro-free original
    stripped = strip_macros(data)
    with zipfile.ZipFile(io.BytesIO(stripped)) as zf:
        names = zf.namelist()
        assert not [n for n in names if "vba" in n.lower()]
        assert b"vbaProject" not in zf.read("word/_rels/document.xml.rels")
        assert b"macroEnabled" not in zf.read("[Content_Types].xml")
    check_docx_package(stripped)  # a valid, macro-free DOCX
