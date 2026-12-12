"""Magic-byte format detection (PROMPT §4): extension/MIME are hints only, never trusted."""

from __future__ import annotations

import io
import zipfile
from typing import Literal

from app.core.exceptions import AppError
from app.documents.legacy_doc import is_word_ole
from app.documents.safety import OLE_SIGNATURE, sniff_image_format

Format = Literal["docx", "doc", "pdf", "image"]


def detect_format(data: bytes) -> Format:
    if data.startswith(b"%PDF-"):
        return "pdf"
    if data.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                names = set(zf.namelist())
        except zipfile.BadZipFile as exc:
            raise AppError("INVALID_FILE", "Corrupted or unreadable file.") from exc
        if "[Content_Types].xml" in names and "word/document.xml" in names:
            return "docx"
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
