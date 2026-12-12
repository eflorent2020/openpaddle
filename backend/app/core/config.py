"""Application settings (pydantic-settings). Single source: PROMPT §8 / ARCHITECTURE §11.

Every variable is overridable via environment or `.env`. Validation covers ranges, enums,
the language allowlist, the pepper requirement outside development and the DATABASE_URL scheme.
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Annotated, Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

_LOG_LEVELS = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
_DEVICE_RE = re.compile(r"^(cpu|gpu(:\d+)?)$")
_LANG_CODE_RE = re.compile(r"^[a-z]{2,3}([-_][a-z0-9]+)*$")  # zh-tw, rs_latin, chinese_cht
_MIN_PEPPER_LENGTH = 32
# Keys are parsed positionally after this prefix (ARCHITECTURE §8): lowercase, ends with `_`.
_API_KEY_PREFIX_RE = re.compile(r"^[a-z][a-z0-9]{1,15}_$")

# Env-sourced list fields arrive as comma-separated strings. NoDecode stops pydantic-settings
# from JSON-decoding them first (which rejects "en,fr" and ""), so `_csv_lists` sees the raw value.
CsvList = Annotated[list[str], NoDecode]


def _split_csv(value: object) -> object:
    """Accept comma-separated strings for list fields (env-friendly)."""
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    return value


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
        # `KEY=` (empty, as in .env.example) means "unset -> use the default", not "".
        env_ignore_empty=True,
        # Validation errors must not echo inputs: they would print API_KEY_PEPPER.
        hide_input_in_errors=True,
    )

    # --- app / logging ---
    app_env: Literal["development", "staging", "production"] = "development"
    app_host: str = "0.0.0.0"
    app_port: int = Field(default=8000, ge=1, le=65535)
    log_level: str = "INFO"
    log_format: Literal["json", "text"] = "json"

    # --- database ---
    database_url: str = "sqlite:///./data/app.db"

    # --- auth ---
    api_key_prefix: str = "ocr_"  # fixed per deployment: changing it breaks existing keys
    max_api_keys_per_user: int = Field(default=20, ge=1)  # active keys; POST /v1/keys cap
    api_key_pepper: SecretStr = SecretStr("")  # never printed by repr/logs
    registration_enabled: bool | None = None  # None -> env-dependent (dev true / prod false)
    docs_enabled: bool | None = None  # None -> env-dependent
    cors_origins: CsvList = Field(default_factory=list)

    # --- limits ---
    max_upload_size_mb: int = Field(default=25, gt=0)
    max_pages_native: int = Field(default=100, gt=0)
    max_pages_ocr: int = Field(default=5, gt=0)  # R21 (approved): was 10
    convert_timeout_seconds: int = Field(default=300, gt=0)  # R21 (approved): was 120
    max_image_pixels: int = Field(default=50_000_000, gt=0)
    zip_max_entries: int = Field(default=1000, gt=0)
    zip_max_total_uncompressed_mb: int = Field(default=200, gt=0)
    zip_max_compression_ratio: int = Field(default=100, gt=0)

    # --- PDF ---
    pdf_raster_dpi: int = Field(default=200, ge=72, le=600)
    pdf_raster_max_pixels: int = Field(default=25_000_000, gt=0)
    # Page classifier thresholds (ARCHITECTURE §5.2, rules C1-C4).
    pdf_ocr_min_chars: int = Field(default=50, ge=0)  # C1/C3
    pdf_ocr_image_min_coverage: float = Field(default=0.10, ge=0.0, le=1.0)  # C1
    pdf_ocr_garbage_ratio: float = Field(default=0.10, ge=0.0, le=1.0)  # C2
    pdf_ocr_min_valid_token_ratio: float = Field(default=0.50, ge=0.0, le=1.0)  # C3
    pdf_ocr_image_coverage: float = Field(default=0.80, gt=0.0, le=1.0)  # C4
    pdf_ocr_image_max_chars: int = Field(default=200, ge=0)  # C4

    # --- OCR engine ---
    # paddle: real worker pool | fake: in-process fake workers (tests/demos) | none: no OCR
    ocr_engine: Literal["paddle", "fake", "none"] = "paddle"
    ocr_device: str = "cpu"
    ocr_workers: int = Field(default=1, ge=1, le=32)
    ocr_queue_max: int = Field(default=8, ge=1)  # requests waiting for a worker lease
    ocr_queue_wait_seconds: int = Field(default=60, gt=0)  # max lease wait -> SERVER_BUSY
    # Rough CPU time per OCR page (Phase 0 measurement); only used for Retry-After hints and
    # the startup consistency warning, never for billing or timeouts.
    ocr_est_seconds_per_page: float = Field(default=30.0, gt=0.0)
    ocr_languages: CsvList = Field(
        default_factory=lambda: [
            "fr",
            "en",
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
    )
    ocr_default_language: str = "fr"  # R6 (approved): shared Latin model, reads English too
    ocr_preload_languages: CsvList = Field(default_factory=list)  # empty -> [default]
    ocr_max_loaded_languages: int = Field(default=1, ge=1)
    ocr_model_dir: str = "./models"
    ocr_enable_tables: bool = True
    ocr_enable_formula: bool = False
    ocr_enable_orientation: bool = False
    ocr_enable_unwarping: bool = False
    ocr_cpu_threads: int = Field(default=8, ge=1, le=64)
    # model load budget for the initial pool start; /readyz says "loading" meanwhile
    ocr_startup_timeout_seconds: int = Field(default=600, gt=0)
    # OCR pages (and DOCX embedded images) whose mean line confidence is below this get an
    # OCR_LOW_CONFIDENCE warning; 0 disables it.
    ocr_low_confidence_threshold: float = Field(default=0.80, ge=0.0, le=1.0)
    # Legacy Word .doc: converted to DOCX by a headless LibreOffice process, then the DOCX path.
    # Disabled, or soffice not installed -> .doc is rejected (415) as before.
    legacy_doc_enabled: bool = True
    legacy_doc_soffice: str = "soffice"
    legacy_doc_timeout_seconds: int = Field(default=60, gt=0, le=600)

    # --- concurrency ---
    native_max_concurrency: int = Field(default=4, ge=1)

    # --- rate limiting / quotas / credits ---
    rate_limit_enabled: bool = True
    rate_limit_requests: int = Field(default=60, gt=0)
    rate_limit_window_seconds: int = Field(default=60, gt=0)
    credit_per_ocr_page: float = Field(default=1.0, gt=0.0)
    credit_per_native_page: float = Field(default=0.1, ge=0.0)
    docx_words_per_page: int = Field(default=3000, gt=0)
    usage_monthly_credit_limit: int = Field(default=0, ge=0)  # credits are integers; 0 = unlimited

    # --- validators ---
    @field_validator("cors_origins", "ocr_languages", "ocr_preload_languages", mode="before")
    @classmethod
    def _csv_lists(cls, value: object) -> object:
        return _split_csv(value)

    @field_validator("ocr_languages", "ocr_preload_languages")
    @classmethod
    def _lang_codes(cls, value: list[str]) -> list[str]:
        codes = [code.lower() for code in value]
        for code in codes:
            if not _LANG_CODE_RE.match(code):
                raise ValueError(f"invalid language code: {code!r}")
        return codes

    @field_validator("ocr_default_language")
    @classmethod
    def _default_lang(cls, value: str) -> str:
        return value.strip().lower()

    @field_validator("log_level")
    @classmethod
    def _log_level(cls, value: str) -> str:
        upper = value.upper()
        if upper not in _LOG_LEVELS:
            raise ValueError(f"log_level must be one of {sorted(_LOG_LEVELS)}")
        return upper

    @field_validator("api_key_prefix")
    @classmethod
    def _api_key_prefix(cls, value: str) -> str:
        if not _API_KEY_PREFIX_RE.match(value):
            raise ValueError(
                "API_KEY_PREFIX must match ^[a-z][a-z0-9]{1,15}_$ (e.g. 'ocr_'); keys are "
                "parsed positionally after it"
            )
        return value

    @field_validator("database_url")
    @classmethod
    def _db_scheme(cls, value: str) -> str:
        if not value.startswith(("sqlite:", "postgresql:")):
            raise ValueError("DATABASE_URL must use the sqlite: or postgresql: scheme")
        return value

    @field_validator("ocr_device")
    @classmethod
    def _device(cls, value: str) -> str:
        if not _DEVICE_RE.match(value):
            raise ValueError("OCR_DEVICE must be 'cpu' or 'gpu[:N]'")
        return value

    @model_validator(mode="after")
    def _consistency(self) -> Settings:
        if self.app_env != "development":
            if not self.api_key_pepper.get_secret_value():
                raise ValueError("API_KEY_PEPPER is required outside development")
            if len(self.api_key_pepper.get_secret_value()) < _MIN_PEPPER_LENGTH:
                raise ValueError(
                    f"API_KEY_PEPPER must be at least {_MIN_PEPPER_LENGTH} characters "
                    "outside development"
                )
        if self.ocr_default_language not in self.ocr_languages:
            raise ValueError("OCR_DEFAULT_LANGUAGE must be part of OCR_LANGUAGES")
        if not self.ocr_preload_languages:
            self.ocr_preload_languages = [self.ocr_default_language]
        for code in self.ocr_preload_languages:
            if code not in self.ocr_languages:
                raise ValueError(f"OCR_PRELOAD_LANGUAGES code {code!r} not in OCR_LANGUAGES")
        return self

    def consistency_warnings(self) -> list[str]:
        """Valid-but-suspicious combinations, logged at startup (not fatal)."""
        warnings: list[str] = []
        worst_case = self.max_pages_ocr * self.ocr_est_seconds_per_page
        if worst_case > self.convert_timeout_seconds:
            warnings.append(
                f"MAX_PAGES_OCR x OCR_EST_SECONDS_PER_PAGE = {worst_case:g}s exceeds "
                f"CONVERT_TIMEOUT_SECONDS={self.convert_timeout_seconds}s: max-size OCR requests "
                "will time out (ARCHITECTURE §6.2)"
            )
        return warnings

    # --- resolved flags ---
    @property
    def is_registration_enabled(self) -> bool:
        if self.registration_enabled is None:
            return self.app_env == "development"
        return self.registration_enabled

    @property
    def is_docs_enabled(self) -> bool:
        if self.docs_enabled is None:
            return self.app_env == "development"
        return self.docs_enabled

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_size_mb * 1024 * 1024


@lru_cache
def get_settings() -> Settings:
    return Settings()
