from __future__ import annotations

import io
import zipfile

import pytest

from app.core.exceptions import AppError
from app.documents.safety import (
    OLE_SIGNATURE,
    ZipLimits,
    check_docx_package,
    check_zip_safety,
    parse_xml,
    sniff_image_format,
)
from tests.fixtures.docx_builders import build_runs, png_bytes


def make_zip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in entries.items():
            zf.writestr(name, content)
    return buf.getvalue()


def test_valid_docx_passes() -> None:
    check_docx_package(build_runs())


def test_corrupted_zip() -> None:
    with pytest.raises(AppError) as exc:
        check_zip_safety(b"not a zip at all")
    assert exc.value.code == "INVALID_FILE"


def test_zip_bomb_ratio() -> None:
    bomb = make_zip({"bomb.txt": b"\0" * (5 * 1024 * 1024)})
    with pytest.raises(AppError, match="ratio"):
        check_zip_safety(bomb)


def test_too_many_entries() -> None:
    data = make_zip({f"f{i}.txt": b"x" for i in range(1200)})
    with pytest.raises(AppError, match="too many entries"):
        check_zip_safety(data)


def test_total_uncompressed_limit() -> None:
    data = make_zip({"a.txt": b"x" * 1000, "b.txt": b"y" * 1000})
    with pytest.raises(AppError, match="uncompressed size"):
        check_zip_safety(data, ZipLimits(max_total_uncompressed_bytes=1500))


def test_path_traversal() -> None:
    for name in (
        "../evil.txt",
        "/abs.txt",
        "sub/../../evil.txt",
        "C:\\evil.txt",
        "sub\\..\\evil.txt",
    ):
        data = make_zip({name: b"x"})
        with pytest.raises(AppError, match="Unsafe archive entry"):
            check_zip_safety(data)


def test_ole_encrypted_rejected() -> None:
    with pytest.raises(AppError) as exc:
        check_docx_package(OLE_SIGNATURE + b"\0" * 100)
    assert exc.value.code == "UNSUPPORTED_FORMAT"


def test_docm_rejected() -> None:
    data = build_runs()
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        entries = {name: zf.read(name) for name in zf.namelist()}
    entries["word/vbaProject.bin"] = b"fake-macro"
    entries["[Content_Types].xml"] = entries["[Content_Types].xml"].replace(
        b"</Types>",
        b'<Override PartName="/word/vbaProject.bin" '
        b'ContentType="application/vnd.ms-office.vbaProject"/></Types>',
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, content in entries.items():
            zf.writestr(name, content)
    with pytest.raises(AppError) as exc:
        check_docx_package(buf.getvalue())
    assert exc.value.code == "UNSUPPORTED_FORMAT"


def test_non_ooxml_zip_rejected() -> None:
    with pytest.raises(AppError) as exc:
        check_docx_package(make_zip({"hello.txt": b"world"}))
    assert exc.value.code == "UNSUPPORTED_FORMAT"


def test_image_sniffing() -> None:
    assert sniff_image_format(png_bytes((1, 2, 3))) == "png"
    assert sniff_image_format(b"\xff\xd8\xff\xe0jpeg") == "jpeg"
    assert sniff_image_format(b"BMxxxx") == "bmp"
    assert sniff_image_format(b"II*\x00tiff") == "tiff"
    assert sniff_image_format(b"MM\x00*tiff") == "tiff"
    assert sniff_image_format(b"RIFF\x00\x00\x00\x00WEBPdata") == "webp"
    assert sniff_image_format(b"GIF89a") == "gif"
    assert sniff_image_format(b"unknown") is None


def test_hardened_parser_no_entity_expansion() -> None:
    xml = b'<?xml version="1.0"?><!DOCTYPE r [<!ENTITY x "EXPANDED">]><r>&x;</r>'
    root = parse_xml(xml)
    assert "EXPANDED" not in (root.text or "")
