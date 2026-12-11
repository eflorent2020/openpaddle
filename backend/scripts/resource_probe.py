"""Phase 8 resource review: peak RSS under maximum-size inputs (measured, not guessed).

Run one scenario per process:  .venv/bin/python scripts/resource_probe.py <scenario>
Scenarios: max_docx (24 MB), max_native_pdf (100 pages), max_ocr_pdf (5 scanned pages,
fake engine), max_image (49 MP, under the 50 MP guard). Real OCR worker memory is the
Phase 0 measurement (3.6-4.0 GB peak, docs/paddle-notes.md §8).
"""

from __future__ import annotations

import io
import resource
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.core.config import Settings  # noqa: E402
from app.documents.ingest import ConvertOptions, InputDocument  # noqa: E402
from app.engines.fake import FakeOcrEngine  # noqa: E402
from app.services.conversion_service import ConversionService  # noqa: E402


def peak_mb() -> float:
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024


def settings() -> Settings:
    return Settings(
        _env_file=None,
        api_key_pepper="probe-pepper-0123456789abcdef",
        ocr_engine="fake",
        database_url="sqlite:///:memory:",
    )


def max_docx() -> bytes:
    import random

    from docx import Document
    from PIL import Image

    rng = random.Random(42)
    d = Document()
    d.add_heading("Document volumineux", level=1)
    for i in range(120):
        d.add_paragraph(
            f"Paragraphe {i} avec du texte courant pour atteindre la taille maximale. " * 3
        )
    for _ in range(10):
        img = Image.new("RGB", (900, 900))
        img.putdata(
            [(rng.randrange(256), rng.randrange(256), rng.randrange(256)) for _ in range(900 * 900)]
        )
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        d.add_picture(io.BytesIO(buf.getvalue()))
    out = io.BytesIO()
    d.save(out)
    return out.getvalue()


def max_native_pdf() -> bytes:
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    for page in range(100):
        c.setFont("Helvetica", 11)
        for line in range(40):
            c.drawString(
                72, 780 - line * 16, f"Page {page + 1} ligne {line + 1} : texte natif extractible."
            )
        c.showPage()
    c.save()
    return buf.getvalue()


def max_ocr_pdf() -> bytes:
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas

    from tests.fixtures.pdf_builders import scanned_page_image

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    for page in range(5):
        png = scanned_page_image([f"Page scannée {page + 1}", "Ligne de texte OCR."])
        c.drawImage(ImageReader(io.BytesIO(png)), 0, 0, width=A4[0], height=A4[1])
        c.showPage()
    c.save()
    return buf.getvalue()


def max_image() -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (7000, 7000), (120, 140, 160)).save(
        buf, format="PNG"
    )  # 49 MP, compresses tiny
    return buf.getvalue()


SCENARIOS = {
    "max_docx": (max_docx, "docx"),
    "max_native_pdf": (max_native_pdf, "pdf"),
    "max_ocr_pdf": (max_ocr_pdf, "pdf"),
    "max_image": (max_image, "png"),
}


def main() -> int:
    name = sys.argv[1]
    builder, ext = SCENARIOS[name]
    data = builder()
    print(f"{name}: input {len(data) / 1e6:.1f} MB", flush=True)
    service = ConversionService(FakeOcrEngine(), settings())
    result = service.convert(InputDocument(data, f"probe.{ext}"), ConvertOptions())
    print(
        f"{name}: OK pages={result.page_count} native={result.native_pages} ocr={result.ocr_pages} "
        f"md_chars={len(result.markdown)} time={result.processing_time_ms}ms peak_rss={peak_mb():.0f}MB"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
