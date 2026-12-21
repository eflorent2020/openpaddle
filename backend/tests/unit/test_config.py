from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from app.core.config import Settings

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def make(**overrides: object) -> Settings:
    base: dict[str, object] = {"_env_file": None}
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


def test_auth_defaults_follow_design() -> None:
    """e-actes.app DESIGN.md: issuer, resource -> scope, client, roles; JWKS derived."""
    s = make()
    assert s.auth_issuer == "https://api.e-actes.app"
    assert s.auth_jwks_url == "https://api.e-actes.app/.well-known/jwks.json"
    assert s.auth_resource == "https://ocr.e-actes.app"
    assert s.auth_client_id == "eactes-desktop"
    assert s.auth_scope == "ocr:convert"
    assert s.auth_roles == ["CUSTOMER", "FREEBIE"]
    local = make(auth_issuer="http://localhost:8085/api")
    assert local.auth_jwks_url == "http://localhost:8085/api/.well-known/jwks.json"
    explicit = make(auth_jwks_url="http://jwks.test/keys.json")
    assert explicit.auth_jwks_url == "http://jwks.test/keys.json"


def test_auth_roles_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUTH_ROLES", "CUSTOMER, FREEBIE")
    assert make().auth_roles == ["CUSTOMER", "FREEBIE"]


def test_validation_errors_hide_inputs() -> None:
    with pytest.raises(ValidationError) as exc_info:
        make(ocr_device="leaky-device-value")
    assert "leaky-device-value" not in str(exc_info.value)


def test_csv_lists_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OCR_LANGUAGES", "en, fr")
    monkeypatch.setenv("OCR_DEFAULT_LANGUAGE", "fr")
    monkeypatch.setenv("CORS_ORIGINS", "http://localhost:4200,https://app.example")
    s = make()
    assert s.ocr_languages == ["en", "fr"]
    assert s.cors_origins == ["http://localhost:4200", "https://app.example"]


def test_empty_env_values_mean_default(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("CORS_ORIGINS", "DOCS_ENABLED", "OCR_PRELOAD_LANGUAGES", "AUTH_JWKS_URL"):
        monkeypatch.setenv(name, "")
    s = make()
    assert s.cors_origins == []
    assert s.docs_enabled is None
    assert s.ocr_preload_languages == ["fr"]
    assert s.auth_jwks_url == "https://api.e-actes.app/.well-known/jwks.json"


def test_env_example_loads_with_documented_defaults() -> None:
    s = Settings(_env_file=PROJECT_ROOT / ".env.example")
    assert s.app_env == "development"
    assert s.cors_origins == []
    assert s.auth_issuer == "https://api.e-actes.app"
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
    assert make(database_url="postgresql+psycopg://u:p@h/db").database_url
    with pytest.raises(ValidationError, match="scheme"):
        make(database_url="mysql+pymysql://u:p@h/db")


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


def test_docs_resolution() -> None:
    assert make(app_env="development").is_docs_enabled is True
    assert make(app_env="production").is_docs_enabled is False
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
    """Docker Compose reads `KEY=   # note` as the value "# note": an unset variable
    would silently become the comment text instead of falling back to its default."""
    import re
    from pathlib import Path

    text = (Path(__file__).resolve().parents[2] / ".env.example").read_text(encoding="utf-8")
    offenders = [ln for ln in text.splitlines() if re.match(r"^[A-Z_]+=\s+#", ln)]
    assert offenders == []
