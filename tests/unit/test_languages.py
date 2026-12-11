from __future__ import annotations

import pytest

from app.engines.paddle import languages


def test_iso_mapping() -> None:
    assert languages.to_paddle("ja") == "japan"
    assert languages.to_paddle("zh") == "ch"
    assert languages.to_paddle("zh-Hant") == "chinese_cht"
    assert languages.to_paddle("ko") == "korean"
    assert languages.to_paddle("fr") == "fr"
    assert languages.to_paddle("FR") == "fr"


def test_unsupported() -> None:
    with pytest.raises(ValueError):
        languages.to_paddle("xx")
    assert not languages.is_supported("fi")  # not in the engine's Latin set
    assert languages.is_supported("de")


def test_model_sharing() -> None:
    fr = languages.model_info("fr")
    de = languages.model_info("de")
    assert fr["rec"] == de["rec"] == "latin_PP-OCRv5_mobile_rec"
    assert fr["shared"] == "latin"
    en = languages.model_info("en")
    assert en["rec"] == "PP-OCRv5_server_rec"
    ru = languages.model_info("ru")
    assert ru["rec"] == "eslav_PP-OCRv5_mobile_rec"
    ar = languages.model_info("ar")
    assert ar["rec"] == "arabic_PP-OCRv3_mobile_rec"
    assert "fallback" in ar["note"]
    hi = languages.model_info("hi")
    assert hi["rec"] == "devanagari_PP-OCRv3_mobile_rec"


def test_allowlist_codes_all_supported() -> None:
    codes = [
        "en",
        "fr",
        "de",
        "es",
        "it",
        "pt",
        "nl",
        "ru",
        "uk",
        "ar",
        "ja",
        "ko",
        "zh",
        "el",
        "th",
    ]
    for code in codes:
        assert languages.is_supported(code), code


@pytest.mark.parametrize(
    ("code", "paddle"),
    [
        ("rs_latin", "rs_latin"),
        ("rs_cyrillic", "rs_cyrillic"),
        ("chinese_cht", "chinese_cht"),
        ("zh-TW", "chinese_cht"),
        ("zh_tw", "chinese_cht"),
        (" FR ", "fr"),
    ],
)
def test_paddle_codes_with_underscores(code: str, paddle: str) -> None:
    assert languages.to_paddle(code) == paddle


def test_model_key_groups_shared_models() -> None:
    assert languages.model_key("fr") == languages.model_key("de") == languages.model_key("pt")
    assert languages.model_key("ru") == languages.model_key("uk")
    assert languages.model_key("fr") != languages.model_key("en")
