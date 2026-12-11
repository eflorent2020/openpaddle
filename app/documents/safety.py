"""Input safety: ZIP/DOCX guards, hardened XML parsing, image format sniffing (PROMPT §4).

Library-level: raises AppError with API error codes; no HTTP knowledge.
ZIP checks run BEFORE any library parses the package. python-docx 1.2 already parses
with resolve_entities=False (plus lxml defaults no_network=True, load_dtd=False);
our own walks use `hardened_parser()` explicitly.
"""

from __future__ import annotations

import io
import zipfile
from dataclasses import dataclass

from lxml import etree

from app.core.exceptions import AppError

OLE_SIGNATURE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"  # encrypted OOXML / legacy .doc


@dataclass(frozen=True)
class ZipLimits:
    max_entries: int = 1000
    max_total_uncompressed_bytes: int = 200 * 1024 * 1024
    max_compression_ratio: int = 100


def hardened_parser() -> etree.XMLParser:
    return etree.XMLParser(
        resolve_entities=False,
        no_network=True,
        dtd_validation=False,
        load_dtd=False,
        huge_tree=False,
    )


def parse_xml(data: bytes) -> etree._Element:
    return etree.fromstring(data, parser=hardened_parser())


def check_zip_safety(data: bytes, limits: ZipLimits | None = None) -> None:
    """Entry count, total uncompressed size, per-entry ratio, path traversal."""
    lim = limits if limits is not None else ZipLimits()
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            infos = zf.infolist()
    except zipfile.BadZipFile as exc:
        raise AppError("INVALID_FILE", "Corrupted or unreadable file.") from exc
    if len(infos) > lim.max_entries:
        raise AppError("INVALID_FILE", "Archive has too many entries.")
    total = 0
    for info in infos:
        name = info.filename.replace("\\", "/")  # normalize before traversal checks
        if name.startswith("/") or ".." in name.split("/") or ":" in name.split("/")[0]:
            raise AppError("INVALID_FILE", "Unsafe archive entry name.")
        total += info.file_size
        if total > lim.max_total_uncompressed_bytes:
            raise AppError("INVALID_FILE", "Archive uncompressed size exceeds the limit.")
        if (
            info.compress_size > 0
            and info.file_size / info.compress_size > lim.max_compression_ratio
        ):
            raise AppError("INVALID_FILE", "Archive entry compression ratio exceeds the limit.")
        if info.compress_size == 0 and info.file_size > lim.max_total_uncompressed_bytes:
            raise AppError("INVALID_FILE", "Archive entry exceeds the size limit.")


def sniff_image_format(data: bytes) -> str | None:
    """Magic-byte image format detection (extension/MIME are never trusted)."""
    if data.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"BM"):
        return "bmp"
    if data.startswith((b"II*\x00", b"MM\x00*")):
        return "tiff"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data.startswith(b"GIF87a") or data.startswith(b"GIF89a"):
        return "gif"
    return None


def check_docx_package(data: bytes, limits: ZipLimits | None = None) -> None:
    """ZIP safety + reject macro-enabled (.docm) and encrypted/IRM packages."""
    if data.startswith(OLE_SIGNATURE):
        raise AppError("UNSUPPORTED_FORMAT", "Encrypted or legacy Office files are not supported.")
    check_zip_safety(data, limits)
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        names = set(zf.namelist())
        if "[Content_Types].xml" not in names:
            raise AppError("UNSUPPORTED_FORMAT", "Not an OOXML package.")
        content_types = zf.read("[Content_Types].xml")
        if b"vbaProject" in content_types or b"macroEnabled" in content_types:
            raise AppError("UNSUPPORTED_FORMAT", "Macro-enabled documents are not supported.")
        root = parse_xml(content_types)
        main_ok = any(
            el.get("PartName") == "/word/document.xml"
            and "wordprocessingml.document.main" in (el.get("ContentType") or "")
            for el in root
        )
        if not main_ok:
            raise AppError("UNSUPPORTED_FORMAT", "Not a WordprocessingML document.")
