from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from app.core.config import Settings

PROJECT_ROOT = Path(__file__).resolve().parents[2]
PEPPER = "p" * 32  # minimum length outside development


def make(**overrides: object) -> Settings:
    base: dict[str, object] = {"_env_file": None, "api_key_pepper": PEPPER}
    base.update(overrides)
    return Settings(**base)  # type: ignore[arg-type]


def test_assumed_defaults() -> None:
    s = make()
    assert s.max_upload_size_mb == 25
    assert s.max_pages_native == 100
    assert s.max_pages_ocr == 5  # R21 (approved)
    assert s.convert_timeout_seconds == 300  # R21 (approved)
    assert s.ocr_default_language == "fr"  # R6 (approved)
    assert s.ocr_preload_languages == ["fr"]
    assert s.ocr_queue_wait_seconds == 60
    assert s.ocr_est_seconds_per_page == 30.0
    assert s.credit_per_ocr_page == 1.0
    assert s.credit_per_native_page == 0.1
    assert s.docx_words_per_page == 3000
    assert s.usage_monthly_credit_limit == 0
    assert isinstance(s.usage_monthly_credit_limit, int)
    assert s.ocr_device == "cpu"
    assert s.ocr_workers == 1
    assert s.ocr_enable_formula is False
    assert s.ocr_max_loaded_languages == 1
    assert s.max_upload_bytes == 25 * 1024 * 1024


def test_pepper_required_outside_development() -> None:
    with pytest.raises(ValidationError, match="API_KEY_PEPPER"):
        Settings(_env_file=None, app_env="production")
    with pytest.raises(ValidationError, match="at least 32 characters"):
        Settings(_env_file=None, app_env="production", api_key_pepper="short")
    s = Settings(_env_file=None, app_env="production", api_key_pepper=PEPPER)
    assert s.app_env == "production"
    # development tolerates a short or empty pepper
    assert Settings(_env_file=None, app_env="development").app_env == "development"


def test_pepper_is_secret() -> None:
    s = make(api_key_pepper="SUPER-SECRET-PEPPER-VALUE-0123456789")
    assert "SUPER-SECRET" not in repr(s)
    assert "SUPER-SECRET" not in str(s.model_dump())
    assert s.api_key_pepper.get_secret_value().startswith("SUPER-SECRET")


def test_validation_errors_hide_inputs() -> None:
    with pytest.raises(ValidationError) as exc_info:
        Settings(_env_file=None, app_env="production", api_key_pepper="leaky-pepper")
    assert "leaky-pepper" not in str(exc_info.value)


def test_csv_lists_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OCR_LANGUAGES", "en, fr")
    monkeypatch.setenv("OCR_DEFAULT_LANGUAGE", "fr")
    monkeypatch.setenv("CORS_ORIGINS", "http://localhost:4200,https://app.example")
    s = make()
    assert s.ocr_languages == ["en", "fr"]
    assert s.cors_origins == ["http://localhost:4200", "https://app.example"]


def test_empty_env_values_mean_default(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("CORS_ORIGINS", "REGISTRATION_ENABLED", "DOCS_ENABLED", "OCR_PRELOAD_LANGUAGES"):
        monkeypatch.setenv(name, "")
    s = make()
    assert s.cors_origins == []
    assert s.registration_enabled is None
    assert s.docs_enabled is None
    assert s.ocr_preload_languages == ["fr"]


def test_env_example_loads_with_documented_defaults() -> None:
    s = Settings(_env_file=PROJECT_ROOT / ".env.example")
    assert s.app_env == "development"
    assert s.cors_origins == []
    assert s.is_registration_enabled is True
    assert s.ocr_languages[:2] == ["fr", "en"]
    assert s.ocr_default_language == "fr"
    assert s.ocr_preload_languages == ["fr"]
    assert s.max_upload_size_mb == 25
    assert s.max_pages_ocr == 5
    assert s.convert_timeout_seconds == 300
    assert s.pdf_ocr_image_min_coverage == 0.10
    assert s.pdf_ocr_min_valid_token_ratio == 0.50
    assert s.consistency_warnings() == []  # shipped defaults are self-consistent


def test_database_url_scheme_check() -> None:
    with pytest.raises(ValidationError, match="scheme"):
        make(database_url="mysql://localhost/db")
    assert make(database_url="sqlite:///./data/x.db").database_url.startswith("sqlite:")
    assert make(database_url="postgresql://u:p@h/db").database_url.startswith("postgresql:")


def test_language_allowlist_consistency() -> None:
    with pytest.raises(ValidationError, match="OCR_DEFAULT_LANGUAGE"):
        make(ocr_default_language="xx")
    with pytest.raises(ValidationError, match="OCR_PRELOAD_LANGUAGES"):
        make(ocr_preload_languages=["fr", "zz"])
    s = make(ocr_languages="fr,en", ocr_default_language="fr")
    assert s.ocr_preload_languages == ["fr"]  # empty preload resolves to default


def test_csv_list_parsing() -> None:
    s = make(cors_origins="http://a.test, http://b.test", ocr_languages="fr, en")
    assert s.cors_origins == ["http://a.test", "http://b.test"]
    assert s.ocr_languages == ["fr", "en"]


def test_device_validation() -> None:
    assert make(ocr_device="gpu:0").ocr_device == "gpu:0"
    assert make(ocr_device="gpu").ocr_device == "gpu"
    with pytest.raises(ValidationError, match="OCR_DEVICE"):
        make(ocr_device="tpu")


def test_registration_and_docs_resolution() -> None:
    assert make(app_env="development").is_registration_enabled is True
    prod = make(app_env="production")
    assert prod.is_registration_enabled is False
    assert prod.is_docs_enabled is False
    assert make(app_env="production", registration_enabled=True).is_registration_enabled is True
    assert make(app_env="development", docs_enabled=False).is_docs_enabled is False


def test_range_validation() -> None:
    with pytest.raises(ValidationError):
        make(max_pages_ocr=0)
    with pytest.raises(ValidationError):
        make(pdf_raster_dpi=10)
    with pytest.raises(ValidationError):
        make(pdf_ocr_garbage_ratio=1.5)
    with pytest.raises(ValidationError):
        make(credit_per_ocr_page=0)


def test_log_level_normalization() -> None:
    assert make(log_level="debug").log_level == "DEBUG"
    with pytest.raises(ValidationError, match="log_level"):
        make(log_level="verbose")


@pytest.mark.parametrize("prefix", ["ocr_", "acme2_", "ab_"])
def test_api_key_prefix_valid(prefix: str) -> None:
    assert make(api_key_prefix=prefix).api_key_prefix == prefix


@pytest.mark.parametrize(
    "prefix", ["", "ocr", "OCR_", "a_", "1ab_", "a b_", "ocr__", "o-cr_", "a" * 17 + "_"]
)
def test_api_key_prefix_invalid(prefix: str) -> None:
    with pytest.raises(ValidationError, match="API_KEY_PREFIX"):
        make(api_key_prefix=prefix)


def test_classifier_settings_match_architecture() -> None:
    fields = set(Settings.model_fields)
    assert {
        "pdf_ocr_min_chars",
        "pdf_ocr_image_min_coverage",
        "pdf_ocr_garbage_ratio",
        "pdf_ocr_min_valid_token_ratio",
        "pdf_ocr_image_coverage",
        "pdf_ocr_image_max_chars",
    } <= fields
    # superseded by the ARCHITECTURE §5.2 rewrite
    assert not {"pdf_ocr_char_density", "pdf_ocr_min_token_ratio"} & fields
    with pytest.raises(ValidationError):
        make(pdf_ocr_min_valid_token_ratio=1.5)


def test_consistency_warning_when_ocr_cannot_fit_timeout() -> None:
    assert make().consistency_warnings() == []  # 5 x 30 s = 150 s <= 300 s
    warnings = make(max_pages_ocr=10, convert_timeout_seconds=120).consistency_warnings()
    assert len(warnings) == 1
    assert "CONVERT_TIMEOUT_SECONDS=120" in warnings[0]


def test_consistency_warning_logged_at_startup(caplog: pytest.LogCaptureFixture) -> None:
    import logging

    from app.main import create_app

    # configure_logging() resets the root handlers, so listen on the module logger itself.
    app_logger = logging.getLogger("app.main")
    app_logger.addHandler(caplog.handler)
    try:
        create_app(make(max_pages_ocr=10, convert_timeout_seconds=120, log_format="text"))
    finally:
        app_logger.removeHandler(caplog.handler)
    assert any(r.getMessage() == "config_warning" for r in caplog.records)


def test_env_example_has_no_inline_comment_after_empty_value() -> None:
    """Docker Compose reads `KEY=   # note` as the value "# note": an unset API_KEY_PEPPER
    would silently become the comment text (long enough to pass validation)."""
    import re
    from pathlib import Path

    text = (Path(__file__).resolve().parents[2] / ".env.example").read_text(encoding="utf-8")
    offenders = [ln for ln in text.splitlines() if re.match(r"^[A-Z_]+=\s+#", ln)]
    assert offenders == []
