"""Language registry: public ISO-ish codes -> PaddleOCR codes (Phase 0 notes §7).

No paddle imports at module level (default tests run without paddle). The mapping is
transcribed from the installed paddleocr 3.8.0 `_get_ocr_model_names`; a runtime
cross-check against the engine runs in each paddle worker at start-up
(verify_against_engine).
"""

from __future__ import annotations

LATIN_LANGS = frozenset(
    [
        "af",
        "az",
        "bs",
        "cs",
        "cy",
        "da",
        "de",
        "es",
        "et",
        "fr",
        "ga",
        "hr",
        "hu",
        "id",
        "is",
        "it",
        "ku",
        "la",
        "lt",
        "lv",
        "mi",
        "ms",
        "mt",
        "nl",
        "no",
        "oc",
        "pi",
        "pl",
        "pt",
        "ro",
        "rs_latin",
        "sk",
        "sl",
        "sq",
        "sv",
        "sw",
        "tl",
        "tr",
        "uz",
        "vi",
    ]
)
ARABIC_LANGS = frozenset({"ar", "fa", "ug", "ur"})
ESLAV_LANGS = frozenset({"ru", "be", "uk"})
CYRILLIC_LANGS = frozenset(
    [
        "ru",
        "rs_cyrillic",
        "be",
        "bg",
        "uk",
        "mn",
        "abq",
        "ady",
        "kbd",
        "ava",
        "dar",
        "inh",
        "che",
        "lbe",
        "lez",
        "tab",
    ]
)
DEVANAGARI_LANGS = frozenset(
    ["hi", "mr", "ne", "bh", "mai", "ang", "bho", "mah", "sck", "new", "gom", "sa", "bgc"]
)
SPECIFIC_LANGS = frozenset({"ch", "en", "korean", "japan", "chinese_cht", "te", "ka", "ta"})
V5_EXTRA = frozenset({"th", "el"})

SUPPORTED_PADDLE_CODES = (
    LATIN_LANGS
    | ARABIC_LANGS
    | ESLAV_LANGS
    | CYRILLIC_LANGS
    | DEVANAGARI_LANGS
    | SPECIFIC_LANGS
    | V5_EXTRA
)

# public ISO-ish -> paddle code (identity when already a paddle code)
ISO_TO_PADDLE = {
    "ja": "japan",
    "ko": "korean",
    "zh": "ch",
    "zh-hans": "ch",
    "zh-hant": "chinese_cht",
    "zh-tw": "chinese_cht",
    "zh-cn": "ch",
    "el": "el",
    "gr": "el",
}


def normalize(code: str) -> str:
    return code.strip().lower()


def to_paddle(code: str) -> str:
    """Map a public code to a Paddle code; ValueError when unsupported.

    Paddle's own codes keep their underscore (rs_latin, chinese_cht); ISO tags accept
    either separator (zh-TW, zh_tw)."""
    normalized = normalize(code)
    for candidate in (
        ISO_TO_PADDLE.get(normalized.replace("_", "-")),
        normalized,
        normalized.replace("-", "_"),
    ):
        if candidate is not None and candidate in SUPPORTED_PADDLE_CODES:
            return candidate
    raise ValueError(f"unsupported language: {code!r}")


def is_supported(code: str) -> bool:
    try:
        to_paddle(code)
    except ValueError:
        return False
    return True


def model_info(code: str) -> dict[str, str]:
    """det/rec model names + sharing/quality notes (for /v1/capabilities)."""
    paddle = to_paddle(code)
    if paddle in ("ch", "chinese_cht", "en", "japan"):
        return {
            "det": "PP-OCRv5_server_det",
            "rec": "PP-OCRv5_server_rec",
            "shared": "cjk-en",
            "note": "CJK+EN server model; French accents not covered — use a Latin code for mixed FR/EN.",
        }
    if paddle in LATIN_LANGS:
        return {
            "det": "PP-OCRv5_server_det",
            "rec": "latin_PP-OCRv5_mobile_rec",
            "shared": "latin",
            "note": "Shared by all Latin-script languages (mixed FR/EN works with any Latin code).",
        }
    if paddle in ESLAV_LANGS:
        return {
            "det": "PP-OCRv5_server_det",
            "rec": "eslav_PP-OCRv5_mobile_rec",
            "shared": "eslav",
            "note": "East-Slavic shared model.",
        }
    if paddle in ("korean", "th", "el"):
        return {
            "det": "PP-OCRv5_server_det",
            "rec": f"{paddle}_PP-OCRv5_mobile_rec",
            "shared": paddle,
            "note": "",
        }
    group = (
        "arabic"
        if paddle in ARABIC_LANGS
        else "cyrillic"
        if paddle in CYRILLIC_LANGS
        else "devanagari"
        if paddle in DEVANAGARI_LANGS
        else paddle
    )
    return {
        "det": "PP-OCRv3_mobile_det",
        "rec": f"{group}_PP-OCRv3_mobile_rec",
        "shared": group,
        "note": "PP-OCRv3 mobile fallback: lower accuracy than PP-OCRv5 paths.",
    }


def model_key(code: str) -> tuple[str, str]:
    """(det, rec) model names: languages sharing them share one pipeline (fr/de/es...,
    ru/uk), so the per-worker cache never builds the same models twice."""
    info = model_info(code)
    return info["det"], info["rec"]


def verify_against_engine(codes: list[str]) -> None:
    """Startup cross-check against the installed engine (imports paddleocr lazily)."""
    from paddleocr._pipelines.pp_structurev3 import PPStructureV3

    wrapper = PPStructureV3.__new__(PPStructureV3)
    for code in codes:
        paddle = to_paddle(code)
        det, rec = wrapper._get_ocr_model_names(paddle, None)
        if det is None or rec is None:
            raise ValueError(f"engine has no models for language {code!r}")
        if (det, rec) != model_key(code):
            raise ValueError(
                f"language registry out of date for {code!r}: engine uses {det}/{rec}, "
                f"registry says {'/'.join(model_key(code))}"
            )
