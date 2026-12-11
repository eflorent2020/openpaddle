"""Paddle-test configuration: a throwaway model dir for the real-engine tests.

The real cache (`./models/official_models`) is symlinked into a temp dir and the test
manifest is written THERE: tests never rewrite `./models/manifest.json`, which only
`download-models` may produce.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
MODELS = ROOT / "models"


@pytest.fixture(scope="session")
def model_cache(tmp_path_factory: pytest.TempPathFactory) -> Path:
    if not (MODELS / "official_models").is_dir():
        pytest.skip("no model cache; run: python -m app.cli download-models")
    model_dir = tmp_path_factory.mktemp("paddle-models")
    (model_dir / "official_models").symlink_to(MODELS / "official_models")
    os.environ["PADDLE_PDX_CACHE_HOME"] = str(model_dir)
    return model_dir


@pytest.fixture(scope="session")
def paddle_init(model_cache: Path):  # type: ignore[no-untyped-def]
    from app.engines.paddle.models import PaddleInitConfig, write_manifest

    init = PaddleInitConfig(
        model_dir=str(model_cache),
        preload_languages=("fr",),
        languages=("fr", "en"),
        max_loaded_languages=1,
        default_language="fr",
    )
    write_manifest(str(model_cache), init)
    return init
