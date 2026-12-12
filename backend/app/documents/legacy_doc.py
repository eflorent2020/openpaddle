"""Legacy Word (.doc, OLE2 binary) and OpenDocument text (.odt) -> DOCX through a headless
LibreOffice process.

The converted bytes then follow the regular DOCX path (same extractor, same limits, same OCR
of embedded images), so .doc support adds no second extractor to maintain.

Untrusted input, so the converter is boxed:
- a separate process (`soffice`), in its own process group, killed with the group on timeout;
- a throwaway working directory and LibreOffice user profile per call (no shared state, no
  lock files, parallel calls are independent), deleted afterwards;
- macros are never run: headless conversion does not execute document macros, and the
  profile is fresh (macro security at its default "high");
- no shell; the input file name is fixed (`input.doc` / `input.odt`), never the client's name.
Encrypted files cannot be loaded without a password: conversion fails -> INVALID_FILE.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import tempfile
from pathlib import Path

from app.core.exceptions import AppError

OLE_WORD_STREAM = "WordDocument".encode("utf-16-le")


def is_word_ole(data: bytes) -> bool:
    """An OLE2 compound file holding a Word document (directory entries are UTF-16LE names).

    Excel/PowerPoint/encrypted-OOXML containers are OLE2 too but have no WordDocument stream.
    """
    return OLE_WORD_STREAM in data


def soffice_available(binary: str) -> bool:
    return shutil.which(binary) is not None


ODT_MIMETYPE = b"application/vnd.oasis.opendocument.text"


def convert_doc_to_docx(data: bytes, *, binary: str, timeout_seconds: int) -> bytes:
    return convert_to_docx(data, "doc", binary=binary, timeout_seconds=timeout_seconds)


def convert_to_docx(data: bytes, kind: str, *, binary: str, timeout_seconds: int) -> bytes:
    """``kind`` = "doc" or "odt" (the fixed input file extension LibreOffice loads by)."""
    if kind not in ("doc", "odt"):
        raise ValueError(kind)
    if not soffice_available(binary):
        raise AppError("UNSUPPORTED_FORMAT", f".{kind} files are not supported on this server.")
    with tempfile.TemporaryDirectory(prefix="ocr-lo-") as work:
        root = Path(work)
        source = root / f"input.{kind}"
        source.write_bytes(data)
        profile = (root / "profile").as_uri()
        command = [
            binary,
            "--headless",
            "--norestore",
            "--nolockcheck",
            "--nodefault",
            "--nologo",
            f"-env:UserInstallation={profile}",
            "--convert-to",
            "docx:MS Word 2007 XML",
            "--outdir",
            str(root / "out"),
            str(source),
        ]
        env = {
            "HOME": str(root),
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "LANG": "C.UTF-8",
            "SAL_USE_VCLPLUGIN": "svp",  # headless rendering backend, no display needed
        }
        process = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            cwd=root,
            env=env,
            start_new_session=True,  # own process group: the timeout kills all of it
        )
        try:
            process.wait(timeout=timeout_seconds)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()
            raise AppError(
                "CONVERSION_FAILED", f"The .{kind} file could not be converted in time."
            ) from None
        finally:
            if process.poll() is None:  # pragma: no cover - defensive
                os.killpg(process.pid, signal.SIGKILL)
        output = root / "out" / "input.docx"
        if process.returncode != 0 or not output.is_file() or output.stat().st_size == 0:
            raise AppError(
                "INVALID_FILE",
                f"The .{kind} file could not be read (corrupted or password-protected).",
            )
        return output.read_bytes()
