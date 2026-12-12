"""Macro-enabled Word (.docm) -> plain DOCX by removing the macro parts. Macros never run.

A .docm is a DOCX package plus a VBA project: `word/vbaProject.bin` (+ its rels, and
`word/vbaData.xml` for macro settings), a `vbaProject` relationship from the main document,
and the "macroEnabled" content type on the main part. Removing those parts and declaring the
main part as a regular document yields a valid DOCX; the text, styles, numbering and images
are untouched. The result is then re-checked by check_docx_package, which rejects any package
whose content types still mention a VBA project.
"""

from __future__ import annotations

import io
import zipfile

from lxml import etree

from app.core.exceptions import AppError
from app.documents.safety import ZipLimits, check_zip_safety, parse_xml

MACRO_MAIN = "application/vnd.ms-word.document.macroEnabled.main+xml"
DOCX_MAIN = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
_VBA_MARKERS = ("vbaProject", "vbaData", "macroEnabled", "keyMapCustomizations", "wordVBA")


def is_macro_package(content_types: bytes) -> bool:
    return b"vbaProject" in content_types or b"macroEnabled" in content_types


def _is_vba_part(name: str) -> bool:
    lowered = name.lower()
    return any(marker.lower() in lowered for marker in _VBA_MARKERS)


def strip_macros(data: bytes, limits: ZipLimits | None = None) -> bytes:
    """Rebuild the package without its VBA parts; raises INVALID_FILE if it is malformed."""
    check_zip_safety(data, limits)
    out = io.BytesIO()
    try:
        with (
            zipfile.ZipFile(io.BytesIO(data)) as source,
            zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target,
        ):
            for info in source.infolist():
                name = info.filename
                if _is_vba_part(name):
                    continue
                payload = source.read(name)
                if name == "[Content_Types].xml":
                    payload = _clean_content_types(payload)
                elif name.endswith(".rels"):
                    payload = _clean_relationships(payload)
                target.writestr(info, payload)
    except zipfile.BadZipFile as exc:
        raise AppError("INVALID_FILE", "Corrupted or unreadable file.") from exc
    return out.getvalue()


def _clean_content_types(payload: bytes) -> bytes:
    root = parse_xml(payload)
    for element in list(root):
        content_type = element.get("ContentType") or ""
        part = element.get("PartName") or element.get("Extension") or ""
        if content_type == MACRO_MAIN:
            element.set("ContentType", DOCX_MAIN)
        elif _is_vba_part(content_type) or _is_vba_part(part):
            root.remove(element)
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def _clean_relationships(payload: bytes) -> bytes:
    root = parse_xml(payload)
    for element in list(root):
        if _is_vba_part(element.get("Type") or "") or _is_vba_part(element.get("Target") or ""):
            root.remove(element)
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
