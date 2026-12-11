from __future__ import annotations

import pytest

from app.core.exceptions import AppError
from app.documents.detect import detect_format
from app.documents.safety import OLE_SIGNATURE
from tests.fixtures.docx_builders import build_runs, png_bytes


def test_pdf_magic() -> None:
    assert detect_format(b"%PDF-1.7 whatever") == "pdf"


def test_docx_magic() -> None:
    assert detect_format(build_runs()) == "docx"


def test_image_magics() -> None:
    assert detect_format(png_bytes((1, 2, 3))) == "image"
    assert detect_format(b"\xff\xd8\xff\xe0jpegdata") == "image"
    assert detect_format(b"BMxxxx") == "image"
    assert detect_format(b"II*\x00tiff") == "image"
    assert detect_format(b"RIFF\x00\x00\x00\x00WEBPdata") == "image"
    assert detect_format(b"GIF89a") == "image"


def test_zip_without_word_part() -> None:
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("hello.txt", "world")
    with pytest.raises(AppError) as exc:
        detect_format(buf.getvalue())
    assert exc.value.code == "UNSUPPORTED_FORMAT"


def test_ole_rejected() -> None:
    with pytest.raises(AppError) as exc:
        detect_format(OLE_SIGNATURE + b"\0" * 64)
    assert exc.value.code == "UNSUPPORTED_FORMAT"


def test_unknown_rejected() -> None:
    with pytest.raises(AppError) as exc:
        detect_format(b"random bytes without signature")
    assert exc.value.code == "UNSUPPORTED_FORMAT"


def test_corrupt_zip() -> None:
    with pytest.raises(AppError) as exc:
        detect_format(b"PK\x03\x04corrupted")
    assert exc.value.code == "INVALID_FILE"
