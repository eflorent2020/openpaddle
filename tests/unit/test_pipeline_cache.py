"""PipelineCache LRU + CLI download-models wiring (no paddle: builder monkeypatched)."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.core.config import Settings
from app.engines.paddle import adapter
from app.engines.paddle.models import PaddleInitConfig, verify_manifest


def test_lru_eviction(monkeypatch: pytest.MonkeyPatch) -> None:
    builds: list[str] = []

    def fake_build(language: str, init: PaddleInitConfig) -> object:
        builds.append(language)
        return object()

    monkeypatch.setattr(adapter, "build_pipeline", fake_build)
    init = PaddleInitConfig(max_loaded_languages=1)
    cache = adapter.PipelineCache(init)
    first = cache.get("fr")
    assert cache.get("FR") is first  # normalized code shares the entry
    assert cache.get("de") is first  # same Latin models: same pipeline, no rebuild
    assert cache.evictions == 0
    cache.get("en")  # different models: evicts the Latin pipeline (max 1)
    assert builds == ["fr", "en"]
    assert cache.evictions == 1
    cache.get("fr")  # rebuilt after eviction
    assert builds == ["fr", "en", "fr"]


def test_shared_model_languages_share_one_pipeline(monkeypatch: pytest.MonkeyPatch) -> None:
    builds: list[str] = []
    monkeypatch.setattr(
        adapter, "build_pipeline", lambda lang, init: builds.append(lang) or object()
    )
    cache = adapter.PipelineCache(PaddleInitConfig(max_loaded_languages=1))
    for code in ("ru", "uk", "ru", "fr", "es", "it", "pt"):
        cache.get(code)
    assert builds == ["ru", "fr"]


def test_lru_keeps_two(monkeypatch: pytest.MonkeyPatch) -> None:
    builds: list[str] = []
    monkeypatch.setattr(
        adapter, "build_pipeline", lambda lang, init: builds.append(lang) or object()
    )
    cache = adapter.PipelineCache(PaddleInitConfig(max_loaded_languages=2))
    cache.get("fr")
    cache.get("en")
    cache.get("fr")  # still cached
    assert builds == ["fr", "en"]


def test_cli_download_models(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import app.cli as cli
    import app.core.config as config

    settings = Settings(
        _env_file=None,
        api_key_pepper="x",
        ocr_model_dir=str(tmp_path / "models"),
        ocr_languages=["fr", "de", "en", "ru", "uk"],
        ocr_preload_languages=["fr"],
    )
    monkeypatch.setattr(config, "get_settings", lambda: settings)
    built: list[str] = []

    def fake_build(language: str, init: PaddleInitConfig) -> object:
        built.append(language)
        (Path(init.model_dir) / "official_models" / f"model_{language}").mkdir(parents=True)
        return object()

    monkeypatch.setattr(adapter, "build_pipeline", fake_build)
    exit_code = cli.main(["download-models"])
    assert exit_code == 0
    assert built == ["de", "en", "ru"]  # one build per model set (de=fr Latin, ru=uk eslav)
    from app.engines.paddle.models import init_from_settings

    init = init_from_settings(settings)
    ok, reason = verify_manifest(str(tmp_path / "models"), init)
    assert ok, reason
    # the manifest covers every requestable language, not only the preloaded one
    more = settings.model_copy(update={"ocr_languages": ["fr", "de", "en", "ru", "uk", "ar"]})
    ok, reason = verify_manifest(str(tmp_path / "models"), init_from_settings(more))
    assert not ok and "fingerprint" in reason
