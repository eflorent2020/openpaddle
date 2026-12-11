"""Regenerate the derived e2e PDFs from the committed scan images (deterministic).

    .venv/bin/python tests/e2e/make_assets.py

- scan_fr_degraded.pdf: the degraded French scan (rotated 0.8°, noise, JPEG q55) as an
  image-only A4 PDF — a "scanned PDF" with no text layer.
- hybrid_text_scan.pdf: page 1 a real text layer, page 2 the borderless-table scan — the
  hybrid path (native page + OCR page, assembled in page order).

The images themselves were rendered by the Phase 0 spike (synthetic pages, own work; generator
in git history at 69c034d:spike/make_samples.py).
"""

from __future__ import annotations

import io
from pathlib import Path

from PIL import Image
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

ASSETS = Path(__file__).resolve().parent / "assets"


def _new_canvas(buf: io.BytesIO) -> canvas.Canvas:
    c = canvas.Canvas(buf, pagesize=A4, invariant=True)  # invariant: byte-stable output
    c.setTitle("e2e asset")
    return c


def _draw_scan(c: canvas.Canvas, image_path: Path) -> None:
    if image_path.suffix.lower() in (".jpg", ".jpeg"):
        source: str | ImageReader = str(image_path)  # JPEG passthrough (DCT), like a scanner
    else:
        with Image.open(image_path) as image:
            source = ImageReader(image.convert("RGB"))
    c.drawImage(source, 0, 0, width=A4[0], height=A4[1])
    c.showPage()


def scan_pdf() -> bytes:
    buf = io.BytesIO()
    c = _new_canvas(buf)
    _draw_scan(c, ASSETS / "scan_fr_degraded.jpg")
    c.save()
    return buf.getvalue()


def hybrid_pdf() -> bytes:
    buf = io.BytesIO()
    c = _new_canvas(buf)
    c.setFont("Helvetica-Bold", 18)
    c.drawString(72, 770, "Rapport hybride")
    c.setFont("Helvetica", 11)
    lines = [
        "Cette premiere page possede une couche texte native : elle est extraite sans OCR.",
        "La page suivante est une image numerisee (tableau sans bordures), traitee par OCR.",
        "Les deux pages doivent apparaitre dans l'ordre dans le Markdown produit.",
    ]
    for index, line in enumerate(lines):
        c.drawString(72, 730 - index * 16, line)
    c.showPage()
    _draw_scan(c, ASSETS / "borderless_table_en.png")
    c.save()
    return buf.getvalue()


def main() -> None:
    (ASSETS / "scan_fr_degraded.pdf").write_bytes(scan_pdf())
    (ASSETS / "hybrid_text_scan.pdf").write_bytes(hybrid_pdf())
    for path in sorted(ASSETS.iterdir()):
        print(f"{path.name:28s} {path.stat().st_size:>8d} bytes")


if __name__ == "__main__":
    main()
