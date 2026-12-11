"""Opt-in real PP-StructureV3 tests (pytest -m paddle): CPU, cached models.

Gate (PROMPT §12 Phase 5): real FR + EN pages (one with a table), hybrid assembly,
worker fail-fast on a missing manifest, time per page reported.

Each test uses its OWN pool (fresh worker, preloaded with the language it needs):
Paddle native memory is not fully returned on pipeline eviction, so sharing one
worker across languages accumulates RSS and OOMs a small host (measured).
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from app.core.config import Settings
from app.documents.ingest import ConvertOptions, InputDocument
from app.engines.base import OcrPageOptions
from app.engines.paddle.models import PaddleInitConfig
from app.engines.pool import OcrWorkerPool, PoolConfig
from app.services.conversion_service import ConversionService
from tests.fixtures.pdf_builders import build_pdf_mixed

pytestmark = pytest.mark.paddle

ROOT = Path(__file__).resolve().parents[2]
FR_PNG = ROOT / "tests/fixtures/paddle/sample_fr.png"
EN_PNG = ROOT / "tests/fixtures/paddle/sample_en_table.png"


@contextmanager
def real_pool(paddle_init: PaddleInitConfig, preload: str) -> Iterator[OcrWorkerPool]:
    from dataclasses import replace

    init = replace(paddle_init, preload_languages=(preload,))
    # manifest fingerprint covers preload languages: rewrite for this pool's init
    from app.engines.paddle.models import write_manifest

    write_manifest(init.model_dir, init)
    pool = OcrWorkerPool(
        PoolConfig(
            workers=1,
            kind="paddle",
            paddle_init=init,
            job_timeout_seconds=180.0,
            startup_timeout_seconds=180.0,
            queue_wait_seconds=30.0,
        )
    )
    pool.start()
    assert pool.state() == "ok", "pool failed to load models"
    try:
        yield pool
    finally:
        pool.close()


def test_fail_fast_missing_manifest(tmp_path: Path) -> None:
    """Empty model dir -> worker reports startup_error within seconds, no downloads."""
    init = PaddleInitConfig(model_dir=str(tmp_path / "empty"))
    p = OcrWorkerPool(PoolConfig(kind="paddle", paddle_init=init, startup_timeout_seconds=30.0))
    started = time.monotonic()
    p.start()
    elapsed = time.monotonic() - started
    try:
        assert p.state() == "unhealthy"
        assert elapsed < 20.0, f"fail-fast took {elapsed:.1f}s (download attempted?)"
    finally:
        p.close()


def test_real_fr_page(paddle_init: PaddleInitConfig) -> None:
    with real_pool(paddle_init, "fr") as pool:
        lease = pool.acquire_lease(1)
        try:
            started = time.monotonic()
            result = lease.run_page(FR_PNG.read_bytes(), OcrPageOptions(language="fr", dpi=200))
            elapsed = time.monotonic() - started
            print(f"\n[paddle] FR page: {elapsed:.1f}s, confidence={result.mean_confidence}")

            def collect(blocks: list) -> str:  # type: ignore[type-arg]
                parts: list[str] = []
                for b in blocks:
                    parts.extend(n.text for n in getattr(b, "inlines", []) if hasattr(n, "text"))
                    if hasattr(b, "items"):
                        for item in b.items:
                            parts.append(collect(item.blocks))
                return " ".join(parts)

            text = collect(result.blocks)
            assert "société" in text.lower()
            assert "réseau" in text or "Développer" in text
            assert result.mean_confidence is not None and result.mean_confidence > 0.95
            assert elapsed < 180.0
        finally:
            lease.release()


def test_real_en_table(paddle_init: PaddleInitConfig) -> None:
    from app.documents import ir

    with real_pool(paddle_init, "en") as pool:
        lease = pool.acquire_lease(1)
        try:
            started = time.monotonic()
            result = lease.run_page(EN_PNG.read_bytes(), OcrPageOptions(language="en", dpi=200))
            elapsed = time.monotonic() - started
            print(f"\n[paddle] EN table page: {elapsed:.1f}s, confidence={result.mean_confidence}")
            assert not result.warnings, [w.message for w in result.warnings]
            tables = [b for b in result.blocks if isinstance(b, ir.Table)]
            assert len(tables) == 1
            table = tables[0]
            assert len(table.rows) == 5 and len(table.rows[0]) == 4
            flat = " ".join(
                n.text
                for row in table.rows
                for cell in row
                for b in cell.blocks
                for n in getattr(b, "inlines", [])
                if hasattr(n, "text")
            )
            assert "Region" in flat and "1,510" in flat and "+21.8%" in flat
            assert table.meta.confidence is not None and table.meta.confidence > 0.9
        finally:
            lease.release()


def test_real_hybrid_pdf(paddle_init: PaddleInitConfig, settings: Settings) -> None:
    with real_pool(paddle_init, "fr") as pool:
        service = ConversionService(
            pool, settings.model_copy(update={"ocr_model_dir": str(ROOT / "models")})
        )
        started = time.monotonic()
        result = service.convert(InputDocument(build_pdf_mixed(), "hybrid.pdf"), ConvertOptions())
        elapsed = time.monotonic() - started
        print(f"\n[paddle] hybrid PDF (1 native + 1 OCR page): {elapsed:.1f}s total")
        assert result.native_pages == 1 and result.ocr_pages == 1
        assert "Page texte native" in result.markdown
        assert "scannée" in result.markdown.lower()
        native_pos = result.markdown.index("Page texte native")
        ocr_pos = result.markdown.lower().index("scannée")
        assert native_pos < ocr_pos  # page order preserved
        assert result.pages[1].mean_confidence is not None
