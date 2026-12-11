from __future__ import annotations

import pytest

from app.core.exceptions import AppError
from app.documents.pdf.classifier import (
    PdfOptions,
    _valid_token,
    classify_pdf,
    garbage_ratio,
    open_pdf,
    valid_token_ratio,
)
from tests.fixtures.pdf_builders import (
    build_pdf_blank,
    build_pdf_encrypted,
    build_pdf_garbled,
    build_pdf_headings,
    build_pdf_image_caption,
    build_pdf_mixed,
    build_pdf_scanned,
)


def test_text_page_classified_text() -> None:
    result = classify_pdf(build_pdf_headings())
    assert result.page_count == 1
    assert result.pages[0].method == "text"
    assert result.pages[0].char_count > 50


def test_scanned_page_classified_ocr() -> None:
    result = classify_pdf(build_pdf_scanned())
    assert result.pages[0].method == "ocr"
    assert result.pages[0].reason == "few_chars_and_image"
    assert result.ocr_page_numbers == [1]


def test_garbled_tokens_classified_ocr() -> None:
    # literal "(cid:NN)" text is clean ASCII for pypdfium2 -> C3 noise tokens fires
    result = classify_pdf(build_pdf_garbled())
    assert result.pages[0].method == "ocr"
    assert result.pages[0].reason == "noise_tokens"


def test_blank_page_stays_native() -> None:
    result = classify_pdf(build_pdf_blank())
    assert result.pages[0].method == "text"
    assert result.pages[0].char_count == 0


def test_garbage_ratio_helper() -> None:
    assert garbage_ratio("hello world") == 0.0
    assert garbage_ratio("\ufffd" * 5 + "abcde") == 0.5
    assert garbage_ratio("\ue000" * 3 + "abcdef") == pytest.approx(1 / 3)
    assert garbage_ratio("a\x00b\x01cdef") == 0.25
    assert garbage_ratio("a\tb\nc") == 0.0  # tab/newline excluded


def test_valid_token_ratio_helper() -> None:
    assert valid_token_ratio("Le rapport annuel est prêt") == 1.0
    assert valid_token_ratio("12,4 1 510 +21.8%") == 1.0  # numeric tokens pass
    assert valid_token_ratio("12,4 % 1 510 (k€) +21.8%") >= 0.5  # financial page passes C3
    assert valid_token_ratio("日本語のテキスト") == 1.0  # CJK: one word-like token
    assert valid_token_ratio("(cid:123)(cid:456)") == 0.0
    assert valid_token_ratio("") == 0.0


def test_full_page_image_with_caption_classified_ocr() -> None:
    result = classify_pdf(build_pdf_image_caption())
    assert result.pages[0].char_count >= 50
    assert result.pages[0].method == "ocr"
    assert result.pages[0].reason == "full_page_image"


def test_mixed_pages() -> None:
    result = classify_pdf(build_pdf_mixed())
    assert [p.method for p in result.pages] == ["text", "ocr"]
    assert result.ocr_page_numbers == [2]


def test_forced_modes() -> None:
    data = build_pdf_mixed()
    forced_text = classify_pdf(data, PdfOptions(pdf_mode="text"))
    assert all(p.method == "text" for p in forced_text.pages)
    assert forced_text.pages[1].auto_method == "ocr"
    forced_ocr = classify_pdf(data, PdfOptions(pdf_mode="ocr"))
    assert all(p.method == "ocr" for p in forced_ocr.pages)


def test_thresholds_configurable() -> None:
    relaxed = classify_pdf(build_pdf_garbled(), PdfOptions(min_valid_token_ratio=0.0))
    assert relaxed.pages[0].method == "text"
    boundary = classify_pdf(build_pdf_headings(), PdfOptions(min_valid_token_ratio=0.9))
    assert boundary.pages[0].method == "text"


def test_page_limit_native() -> None:
    with pytest.raises(AppError) as exc:
        classify_pdf(build_pdf_mixed(), PdfOptions(max_pages_native=1))
    assert exc.value.code == "DOCUMENT_TOO_MANY_PAGES"
    assert exc.value.status_code == 413


def test_page_limit_ocr() -> None:
    with pytest.raises(AppError) as exc:
        classify_pdf(build_pdf_mixed(), PdfOptions(max_pages_ocr=0))
    assert exc.value.code == "DOCUMENT_TOO_MANY_PAGES"
    assert "1 pages need OCR" in exc.value.message


def test_encrypted_rejected() -> None:
    with pytest.raises(AppError) as exc:
        open_pdf(build_pdf_encrypted("secret"))
    assert exc.value.code == "PDF_ENCRYPTED"
    assert exc.value.status_code == 422


def test_empty_password_allowed() -> None:
    pdf = open_pdf(build_pdf_encrypted(""))
    assert len(pdf) == 1
    pdf.close()


def test_corrupt_pdf() -> None:
    with pytest.raises(AppError) as exc:
        open_pdf(b"%PDF-1.4 garbage")
    assert exc.value.code == "INVALID_FILE"


# ---- review regressions: C3 must judge noise, not scripts or codes


@pytest.mark.parametrize(
    "token",
    ["สวัสดีครับ", "नमस्ते", "مُحَمَّد", "שָׁלוֹם", "été", "l'été", "porte-monnaie"],
)
def test_words_with_combining_marks_are_valid(token: str) -> None:
    assert _valid_token(token)


@pytest.mark.parametrize(
    "token",
    [
        "Q3",
        "COVID-19",
        "AB-1234-X",
        "15h30",
        "v2.1",
        "R&D",
        "km/h",
        "a@b.fr",
        "https://x.fr/a",
        "12,50€",
    ],
)
def test_codes_numbers_and_addresses_are_valid(token: str) -> None:
    assert _valid_token(token)


@pytest.mark.parametrize("token", ["a#3$", "x=y%", "%&*!", "#$%"])
def test_symbol_noise_is_invalid(token: str) -> None:
    assert not _valid_token(token)


def test_hindi_thai_and_parts_lists_pass_c3() -> None:
    assert valid_token_ratio("यह एक परीक्षण वाक्य है जो हिंदी में लिखा गया है") >= 0.9
    assert valid_token_ratio("ภาษาไทย เป็น ภาษา ที่ มี วรรณยุกต์ และ สระ") >= 0.9
    parts = "Réf. AB-1234-X CD-5678-Y EF-9012-Z 12,50 € GH-3456-W 7,20 € IJ-7890-V"
    assert valid_token_ratio(parts) >= PdfOptions().min_valid_token_ratio


def test_pdf_options_defaults_match_settings() -> None:
    from app.core.config import Settings

    settings = Settings(_env_file=None)
    assert PdfOptions.from_settings(settings) == PdfOptions()
    tuned = settings.model_copy(update={"max_pages_ocr": 2, "pdf_raster_dpi": 150})
    opts = PdfOptions.from_settings(tuned, pdf_mode="ocr")
    assert (opts.max_pages_ocr, opts.raster_dpi, opts.pdf_mode) == (2, 150, "ocr")
