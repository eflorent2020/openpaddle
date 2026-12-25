"""Glyphs pdfminer mis-decodes (built-in font encoding), rewritten from pdfium's reading."""

from app.documents.pdf import text_repair as tr


def _char(text: str, x: float, y: float) -> dict:
    return {"text": text, "x0": x - 2, "x1": x + 2, "top": y - 4, "bottom": y + 4}


def test_standard_encoding_readings_map_back_to_windows_1252() -> None:
    assert tr.candidate("Ø") == "é"  # 0xE9
    assert tr.candidate("Ł") == "è"  # 0xE8
    assert tr.candidate("Œ") == "ê"  # 0xEA
    assert tr.candidate("(cid:224)") == "à"
    assert tr.candidate("(cid:146)") == "’"
    assert tr.candidate("(cid:128)") == "€"
    assert tr.candidate("(cid:12)") is None
    assert tr.candidate("a") is None


def test_repaired_when_pdfium_reads_the_candidate_there() -> None:
    chars = [
        _char("t", 10, 10),
        _char("Ø", 14, 10),
        _char("l", 18, 10),
        _char("(cid:146)", 21, 10),
        _char("a", 24, 10),
    ]
    reference = [("t", 10, 10), ("é", 14, 10), ("l", 18, 10), ("’", 21.5, 10), ("a", 24, 10)]
    assert tr.repair_chars(chars, reference) == 2
    assert "".join(c["text"] for c in chars) == "tél’a"


def test_euro_read_as_currency_sign_by_pdfium() -> None:
    chars = [_char("(cid:128)", 10, 10)]
    assert tr.repair_chars(chars, [("¤", 10, 10)]) == 1
    assert chars[0]["text"] == "€"


def test_genuine_letters_stay() -> None:
    chars = [_char("Ø", 10, 10), _char("e", 14, 10)]
    assert tr.repair_chars(chars, [("Ø", 10, 10), ("e", 14, 10)]) == 0, (
        "Danish Ø read the same by pdfium"
    )
    assert chars[0]["text"] == "Ø"
    assert tr.repair_chars([_char("é", 10, 10)], [("e", 10, 10)]) == 0, (
        "only suspicious glyphs are touched"
    )


def test_nothing_near_nothing_changed() -> None:
    chars = [_char("(cid:3)", 10, 10)]
    assert tr.repair_chars(chars, [("x", 100, 100)]) == 0
    assert tr.repair_chars(chars, []) == 0
