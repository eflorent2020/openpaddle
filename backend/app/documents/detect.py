"""Magic-byte format detection (PROMPT §4): extension/MIME are hints only, never trusted."""

from __future__ import annotations

import io
import zipfile
from typing import Literal

from app.core.exceptions import AppError
from app.documents.legacy_doc import ODT_MIMETYPE, is_word_ole
from app.documents.macros import is_macro_package
from app.documents.safety import OLE_SIGNATURE, sniff_image_format

Format = Literal["docx", "doc", "docm", "odt", "pdf", "image"]

# small descriptor entries read during detection; anything bigger is not what it claims to be
_MAX_DESCRIPTOR_BYTES = 1024 * 1024


def detect_format(data: bytes) -> Format:
    if data.startswith(b"%PDF-"):
        return "pdf"
    if data.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                names = set(zf.namelist())
                if "[Content_Types].xml" in names and "word/document.xml" in names:
                    # macro-enabled Word (.docm): its macros are stripped, never run (macros.py)
                    content_types = _small_entry(zf, "[Content_Types].xml")
                    return "docm" if is_macro_package(content_types) else "docx"
                if "mimetype" in names and _small_entry(zf, "mimetype").strip() == ODT_MIMETYPE:
                    return "odt"  # OpenDocument text: converted by LibreOffice (legacy_doc.py)
        except zipfile.BadZipFile as exc:
            raise AppError("INVALID_FILE", "Corrupted or unreadable file.") from exc
        raise AppError("UNSUPPORTED_FORMAT", "Unsupported file format.")
    if sniff_image_format(data) is not None:
        return "image"
    if data.startswith(OLE_SIGNATURE):
        # legacy Word binary: converted to DOCX by LibreOffice (legacy_doc). Other OLE2
        # containers (.xls, .ppt, encrypted OOXML) stay unsupported.
        if is_word_ole(data):
            return "doc"
        raise AppError("UNSUPPORTED_FORMAT", "Encrypted or legacy Office files are not supported.")
    raise AppError("UNSUPPORTED_FORMAT", "Unsupported file format.")


def _small_entry(zf: zipfile.ZipFile, name: str) -> bytes:
    if zf.getinfo(name).file_size > _MAX_DESCRIPTOR_BYTES:
        raise AppError("INVALID_FILE", "Corrupted or unreadable file.")
    return zf.read(name)
