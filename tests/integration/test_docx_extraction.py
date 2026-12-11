from __future__ import annotations

import pytest

from app.core.exceptions import AppError
from app.documents import ir
from app.documents.docx.extractor import DocxExtractOptions, extract_docx
from app.documents.markdown.renderer import render
from app.documents.safety import ZipLimits
from tests.fixtures.docx_builders import (
    BUILDERS,
    build_equations,
    build_images,
    build_runs,
    build_sdt_hidden_comments,
    build_textboxes,
    build_tracked_changes,
)


def test_determinism_byte_identical() -> None:
    data = build_runs()
    first = render(extract_docx(data, filename="a.docx")).markdown
    second = render(extract_docx(data, filename="a.docx")).markdown
    assert first == second
    assert isinstance(first, str)


def test_all_fixtures_deterministic() -> None:
    for name, builder in BUILDERS.items():
        data = builder()
        a = render(extract_docx(data)).markdown
        b = render(extract_docx(data)).markdown
        assert a == b, name


def test_images_assets_and_alt() -> None:
    doc = extract_docx(build_images(), filename="img.docx")
    assert [a.id for a in doc.assets] == ["img_001", "img_002"]
    assert all(a.format == "png" for a in doc.assets)
    images = [b for b in doc.blocks if isinstance(b, ir.Image)]
    assert images[0].alt == "Logo rouge"
    assert images[1].alt == ""


def test_metadata_word_count_and_filename() -> None:
    doc = extract_docx(build_runs(), filename="runs.docx")
    assert doc.metadata.format == "docx"
    assert doc.metadata.filename == "runs.docx"
    assert doc.metadata.page_count == 1  # few words -> ceil(words/3000) = 1
    assert doc.pages == []
    small = extract_docx(build_runs(), options=DocxExtractOptions(words_per_page=1))
    assert small.metadata.page_count > 1


def test_warnings_emitted() -> None:
    cases = [
        (build_tracked_changes, ir.TRACKED_CHANGES_ACCEPTED),
        (build_textboxes, ir.TEXTBOX_FLATTENED),
        (build_equations, ir.EQUATION_FLATTENED),
        (build_sdt_hidden_comments, ir.COMMENTS_IGNORED),
    ]
    for builder, code in cases:
        doc = extract_docx(builder())
        assert code in [w.code for w in doc.warnings], code


def test_hidden_text_dropped() -> None:
    doc = extract_docx(build_sdt_hidden_comments())
    text = render(doc).markdown
    assert "Visible." in text
    assert "Caché." not in text


def test_corrupt_file_rejected() -> None:
    with pytest.raises(AppError) as exc:
        extract_docx(b"definitely not a docx")
    assert exc.value.code == "INVALID_FILE"


def test_zip_limits_configurable() -> None:
    data = build_runs()
    with pytest.raises(AppError):
        extract_docx(data, options=DocxExtractOptions(zip_limits=ZipLimits(max_entries=2)))


def test_empty_document() -> None:
    import io

    from docx import Document

    buf = io.BytesIO()
    Document().save(buf)
    doc = extract_docx(buf.getvalue())
    assert render(doc).markdown == ""
    assert doc.metadata.page_count == 0
