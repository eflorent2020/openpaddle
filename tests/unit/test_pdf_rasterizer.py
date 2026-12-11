from __future__ import annotations

import io

from PIL import Image

from app.documents.pdf.classifier import PdfOptions
from app.documents.pdf.rasterizer import effective_dpi, raster_dimensions, rasterize_page
from tests.fixtures.pdf_builders import build_pdf_headings


def test_rasterize_default_dpi() -> None:
    png, width, height, dpi = rasterize_page(build_pdf_headings(), 1)
    assert dpi == 200
    assert (width, height) == (1654, 2339)
    image = Image.open(io.BytesIO(png))
    assert image.format == "PNG"
    assert image.size == (width, height)
    assert image.mode == "RGB"


def test_pixel_budget_scales_dpi() -> None:
    opts = PdfOptions(raster_max_pixels=1_000_000)
    data = build_pdf_headings()
    png, width, height, dpi = rasterize_page(data, 1, opts)
    assert dpi < 200
    assert width * height <= 1_000_000
    assert Image.open(io.BytesIO(png)).size == (width, height)


def test_dimensions_match_raster() -> None:
    from app.documents.pdf.classifier import classify_pdf

    opts = PdfOptions(raster_dpi=150)
    data = build_pdf_headings()
    decision = classify_pdf(data, opts).pages[0]
    dims = raster_dimensions(decision.width_pt, decision.height_pt, opts)
    _, width, height, _ = rasterize_page(data, 1, opts)
    assert (width, height) == dims


def test_effective_dpi_floor() -> None:
    opts = PdfOptions(raster_dpi=300, raster_max_pixels=1000)
    assert effective_dpi(595.276, 841.89, opts) == 72
