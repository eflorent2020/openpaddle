from __future__ import annotations

from pathlib import Path

from app.engines.paddle.models import (
    PaddleInitConfig,
    fingerprint,
    manifest_path,
    verify_manifest,
    write_manifest,
)


def test_write_and_verify(tmp_path: Path) -> None:
    model_dir = tmp_path / "models"
    (model_dir / "official_models" / "ModelA").mkdir(parents=True)
    (model_dir / "official_models" / "ModelB").mkdir(parents=True)
    init = PaddleInitConfig(model_dir=str(model_dir))
    path = write_manifest(str(model_dir), init)
    assert path == manifest_path(str(model_dir))
    ok, reason = verify_manifest(str(model_dir), init)
    assert ok, reason


def test_missing_manifest(tmp_path: Path) -> None:
    init = PaddleInitConfig(model_dir=str(tmp_path))
    ok, reason = verify_manifest(str(tmp_path), init)
    assert not ok and "download-models" in reason


def test_fingerprint_mismatch(tmp_path: Path) -> None:
    model_dir = tmp_path / "models"
    (model_dir / "official_models").mkdir(parents=True)
    init = PaddleInitConfig(model_dir=str(model_dir))
    write_manifest(str(model_dir), init)
    changed = PaddleInitConfig(model_dir=str(model_dir), enable_formula=True)
    ok, reason = verify_manifest(str(model_dir), changed)
    assert not ok and "fingerprint" in reason
    assert fingerprint(init) != fingerprint(changed)


def test_missing_model_dir(tmp_path: Path) -> None:
    model_dir = tmp_path / "models"
    (model_dir / "official_models" / "ModelA").mkdir(parents=True)
    init = PaddleInitConfig(model_dir=str(model_dir))
    write_manifest(str(model_dir), init)
    (model_dir / "official_models" / "ModelA").rmdir()
    ok, reason = verify_manifest(str(model_dir), init)
    assert not ok and "ModelA" in reason


def test_corrupt_manifest(tmp_path: Path) -> None:
    model_dir = tmp_path / "models"
    model_dir.mkdir()
    manifest_path(str(model_dir)).write_text("{not json", encoding="utf-8")
    ok, reason = verify_manifest(str(model_dir), PaddleInitConfig(model_dir=str(model_dir)))
    assert not ok and "unreadable" in reason
