"""Server-controlled paddle init settings + model manifest (ARCHITECTURE §6.2).

Workers never download models: PaddleX 3.8.0 has no offline flag, so before importing
paddle each worker verifies `<model_dir>/manifest.json` (fingerprint + directories).
`python -m app.cli download-models` builds the pipelines and writes the manifest.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from app.core.config import Settings


@dataclass(frozen=True)
class PaddleInitConfig:
    device: str = "cpu"
    cpu_threads: int = 8
    model_dir: str = "./models"
    enable_tables: bool = True
    enable_formula: bool = False
    enable_orientation: bool = False
    enable_unwarping: bool = False
    preload_languages: tuple[str, ...] = ("fr",)
    # every language a request may ask for (OCR_LANGUAGES): all must be on disk, since a
    # worker that builds a pipeline for a missing model would download it at runtime
    languages: tuple[str, ...] = ()
    max_loaded_languages: int = 1
    default_language: str = "fr"


def _package_version(name: str) -> str:
    try:
        return version(name)
    except PackageNotFoundError:
        return "not-installed"


def fingerprint(init: PaddleInitConfig) -> dict[str, object]:
    return {
        "paddleocr": _package_version("paddleocr"),
        "paddlex": _package_version("paddlex"),
        "paddlepaddle": _package_version("paddlepaddle"),
        "enable_tables": init.enable_tables,
        "enable_formula": init.enable_formula,
        "enable_orientation": init.enable_orientation,
        "enable_unwarping": init.enable_unwarping,
        "languages": sorted(set(init.preload_languages) | set(init.languages)),
    }


def manifest_path(model_dir: str) -> Path:
    return Path(model_dir) / "manifest.json"


def write_manifest(model_dir: str, init: PaddleInitConfig) -> Path:
    official = Path(model_dir) / "official_models"
    dirs = sorted(p.name for p in official.iterdir() if p.is_dir()) if official.is_dir() else []
    payload = {"fingerprint": fingerprint(init), "models": dirs}
    path = manifest_path(model_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path


def verify_manifest(model_dir: str, init: PaddleInitConfig) -> tuple[bool, str]:
    path = manifest_path(model_dir)
    if not path.is_file():
        return False, "models missing or stale - run download-models (no manifest)"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False, "models missing or stale - run download-models (unreadable manifest)"
    if payload.get("fingerprint") != fingerprint(init):
        return False, "models missing or stale - run download-models (fingerprint mismatch)"
    official = Path(model_dir) / "official_models"
    for name in payload.get("models", []):
        if not (official / name).is_dir():
            return False, f"models missing or stale - run download-models (missing {name})"
    return True, ""


def init_from_settings(settings: Settings) -> PaddleInitConfig:
    preload = tuple(settings.ocr_preload_languages or [settings.ocr_default_language])
    return PaddleInitConfig(
        device=settings.ocr_device,
        cpu_threads=settings.ocr_cpu_threads,
        model_dir=settings.ocr_model_dir,
        enable_tables=settings.ocr_enable_tables,
        enable_formula=settings.ocr_enable_formula,
        enable_orientation=settings.ocr_enable_orientation,
        enable_unwarping=settings.ocr_enable_unwarping,
        preload_languages=preload,
        languages=tuple(settings.ocr_languages),
        max_loaded_languages=settings.ocr_max_loaded_languages,
        default_language=settings.ocr_default_language,
    )
