"""Rasterize OCR pages with pypdfium2, one page at a time (PROMPT §3.2).

DPI configurable (default 200); per-page pixel budget checked BEFORE rendering —
the DPI is scaled down to fit (caller adds a warning). Output: PNG bytes (RGB).
"""

from __future__ import annotations

import io
import math

from app.documents.pdf.classifier import PdfOptions, open_pdf


def effective_dpi(width_pt: float, height_pt: float, options: PdfOptions) -> int:
    dpi = options.raster_dpi
    pixels = (width_pt * dpi / 72.0) * (height_pt * dpi / 72.0)
    if pixels > options.raster_max_pixels:
        factor = math.sqrt(options.raster_max_pixels / pixels)
        dpi = max(72, int(dpi * factor))
    return dpi


def raster_dimensions(width_pt: float, height_pt: float, options: PdfOptions) -> tuple[int, int]:
    dpi = effective_dpi(width_pt, height_pt, options)
    # pypdfium2 ceils fractional pixel sizes; match it exactly
    return math.ceil(width_pt * dpi / 72.0), math.ceil(height_pt * dpi / 72.0)


def rasterize_page(
    data: bytes, page_number: int, options: PdfOptions | None = None
) -> tuple[bytes, int, int, int]:
    """Render one page (1-based) -> (png_bytes, width_px, height_px, dpi_used)."""
    opts = options if options is not None else PdfOptions()
    pdf = open_pdf(data)
    try:
        page = pdf[page_number - 1]
        width, height = page.get_size()
        dpi = effective_dpi(width, height, opts)
        bitmap = page.render(scale=dpi / 72.0)
        image = bitmap.to_pil()
        if image.mode != "RGB":
            image = image.convert("RGB")
        out = io.BytesIO()
        image.save(out, format="PNG")
        return out.getvalue(), image.width, image.height, dpi
    finally:
        pdf.close()
