"""Repair of pdfminer glyphs that pdfium reads correctly (simple fonts with a built-in encoding).

Some producers (e.g. OpenText Exstream) embed Type1/CFF fonts with neither /Encoding nor /ToUnicode: the font's
built-in encoding applies, here Windows-1252. pdfium reads it; pdfminer (pdfplumber) falls back to the Adobe
StandardEncoding, so "é" (0xE9) comes out as "Ø", "è" (0xE8) as "Ł", and codes that StandardEncoding leaves empty
(à, ç, ô, €, ’…) as "(cid:N)". Only those suspicious glyphs are touched: the candidate is the byte decoded as
Windows-1252, kept when pdfium sees that character at the same place; otherwise pdfium's own character there.
A genuine "Ø" (Danish text) stays: pdfium reads it too.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from typing import Any

import pypdfium2 as pdfium
from pdfminer.glyphlist import glyphname2unicode
from pdfminer.latin_enc import ENCODING

_CID = re.compile(r"\(cid:(\d+)\)")
# Max distance (pt) between a pdfminer glyph centre and pdfium's nearest character centre.
_NEAR_PT = 3.0
_CANDIDATE_NEIGHBOURS = 4


def _std_to_win() -> dict[str, str]:
    """Character pdfminer outputs through StandardEncoding -> the Windows-1252 character of the same code."""
    table: dict[str, str] = {}
    for name, std, _mac, _win, _pdf in ENCODING:
        if not std or std < 0x80:
            continue
        uni = glyphname2unicode.get(name)
        try:
            win = bytes([std]).decode("cp1252")
        except UnicodeDecodeError:
            continue
        # letters only (Ø, Ł, Œ…): a quote or a dash read through StandardEncoding is an ordinary character
        if uni and uni != win and uni.isalpha():
            table[uni] = win
    return table


STD_TO_WIN = _std_to_win()


def suspicious(text: str) -> bool:
    return text == "�" or text in STD_TO_WIN or text.startswith("(cid:")


def candidate(text: str) -> str | None:
    """The Windows-1252 reading of a suspicious glyph (None when its code is not a Windows-1252 character)."""
    match = _CID.fullmatch(text)
    if match:
        code = int(match.group(1))
        if 0x80 <= code <= 0xFF:
            try:
                return bytes([code]).decode("cp1252")
            except UnicodeDecodeError:
                return None
        return None
    return STD_TO_WIN.get(text)


def repair_chars(
    chars: Iterable[dict[str, Any]], reference: Sequence[tuple[str, float, float]]
) -> int:
    """Rewrites, in place, the `text` of suspicious pdfplumber chars; `reference` = pdfium characters as
    (text, x centre, y centre from the top), page coordinates. Returns the number of chars rewritten."""
    if not reference:
        return 0
    fixed = 0
    for char in chars:
        text = str(char.get("text", ""))
        if not suspicious(text):
            continue
        cx = (float(char["x0"]) + float(char["x1"])) / 2
        cy = (float(char["top"]) + float(char["bottom"])) / 2
        near = sorted(reference, key=lambda p: (p[1] - cx) ** 2 + (p[2] - cy) ** 2)[
            :_CANDIDATE_NEIGHBOURS
        ]
        seen = {p[0] for p in near}
        wanted = candidate(text)
        if wanted and (wanted in seen or (wanted == "€" and "¤" in seen)):  # pdfium reads 0x80 as ¤
            new = wanted
        elif (
            text
            in STD_TO_WIN  # a real letter (e.g. Danish Ø, French œ) unless pdfium confirms the candidate
            or ((near[0][1] - cx) ** 2 + (near[0][2] - cy) ** 2) ** 0.5 > _NEAR_PT
            or not _readable(near[0][0])  # e.g. a Symbol font: pdfium has no better character
        ):
            continue
        else:
            new = near[0][0]  # (cid:N) / U+FFFD: no text of its own, pdfium's reading at that place
        if new != text:
            char["text"] = new
            fixed += 1
    return fixed


def _readable(ch: str) -> bool:
    if ch == "\ufffd" or not ch.isprintable():
        return False
    code = ord(ch)
    return not (0xE000 <= code <= 0xF8FF or code >= 0xF0000)  # private use areas


def pdfium_reference(
    textpage: pdfium.PdfTextPage, page_height: float
) -> list[tuple[str, float, float]]:
    """pdfium's visible characters of a page with their box centres (y from the top, like pdfplumber)."""
    out: list[tuple[str, float, float]] = []
    for index in range(textpage.count_chars()):
        ch = textpage.get_text_range(index, 1)
        if not ch.strip():
            continue
        left, bottom, right, top = textpage.get_charbox(index)
        out.append((ch, (left + right) / 2, page_height - (bottom + top) / 2))
    return out
