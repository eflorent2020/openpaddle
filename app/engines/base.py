"""OcrEngine port (PROMPT §2/§3.3): IR in/out, no paddle types outside engines/paddle.

Unit of admission = one request leasing one worker exclusively (ARCHITECTURE §6.2):
the lease holder sends pages one at a time, then releases. Implementations:
OcrWorkerPool (processes) and FakeOcrEngine (tests). The API is synchronous because
ConversionService.convert() is pure/synchronous (PROMPT §2); routers run it off the
event loop (anyio.to_thread), so blocking here never blocks the loop.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from app.documents import ir


@dataclass(frozen=True)
class OcrPageOptions:
    language: str = "fr"
    page_number: int = 1
    dpi: int = 200  # raster DPI (PDF) or image DPI hint; used for heading size_hint
    use_doc_orientation_classify: bool | None = None
    use_doc_unwarping: bool | None = None
    use_table_recognition: bool | None = None
    use_formula_recognition: bool | None = None
    text_rec_score_thresh: float | None = None


@dataclass
class OcrPageResult:
    blocks: list[ir.Block] = field(default_factory=list)
    assets: list[ir.Asset] = field(default_factory=list)
    mean_confidence: float | None = None
    warnings: list[ir.ConversionWarning] = field(default_factory=list)


class OcrLease(Protocol):
    def run_page(self, png: bytes, options: OcrPageOptions) -> OcrPageResult: ...
    def release(self) -> None: ...


class OcrEngine(Protocol):
    def state(self) -> str:
        """loading | ok | degraded | unhealthy (ARCHITECTURE §6.2 readiness table)."""
        ...

    def acquire_lease(self, ocr_pages: int) -> OcrLease:
        """Block up to the queue-wait budget; raise SERVER_BUSY when full/unhealthy."""
        ...

    def close(self) -> None: ...
