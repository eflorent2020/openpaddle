from __future__ import annotations

import io
from collections.abc import Iterator
from unittest import mock

import pytest
from PIL import Image

from app.core.exceptions import AppError
from app.documents.image_extractor import prepare_image_pages, prepare_single


@pytest.fixture(autouse=True)
def pixel_limit_untouched() -> Iterator[None]:
    original = Image.MAX_IMAGE_PIXELS
    yield
    assert original == Image.MAX_IMAGE_PIXELS  # no process-global mutation


def image_bytes(fmt: str, size: tuple[int, int] = (16, 12), frames: int = 1) -> bytes:
    images = [Image.new("RGB", size, (i * 40 % 255, 80, 120)) for i in range(frames)]
    buf = io.BytesIO()
    if frames > 1:
        images[0].save(buf, format=fmt, save_all=True, append_images=images[1:])
    else:
        images[0].save(buf, format=fmt)
    return buf.getvalue()


def test_png_single_page() -> None:
    pages = prepare_image_pages(image_bytes("PNG"), max_pixels=1_000_000)
    assert len(pages) == 1
    page = pages[0]
    assert page.page_number == 1 and page.width == 16 and page.height == 12
    assert page.png.startswith(b"\x89PNG")
    assert page.dpi == 200  # no metadata -> default hint


def test_jpeg_bmp_webp() -> None:
    for fmt in ("JPEG", "BMP", "WEBP"):
        pages = prepare_image_pages(image_bytes(fmt), max_pixels=1_000_000)
        assert len(pages) == 1, fmt
        assert pages[0].png.startswith(b"\x89PNG"), fmt


def test_multipage_tiff() -> None:
    pages = prepare_image_pages(image_bytes("TIFF", frames=3), max_pixels=1_000_000)
    assert [p.page_number for p in pages] == [1, 2, 3]
    assert all(p.png.startswith(b"\x89PNG") for p in pages)


def test_dpi_hint_from_metadata() -> None:
    buf = io.BytesIO()
    Image.new("RGB", (10, 10)).save(buf, format="PNG", dpi=(300, 300))
    pages = prepare_image_pages(buf.getvalue(), max_pixels=1_000_000)
    assert pages[0].dpi == 300


def test_pixel_budget_rejected() -> None:
    with pytest.raises(AppError) as exc:
        prepare_image_pages(image_bytes("PNG", size=(2000, 2000)), max_pixels=1000)
    assert exc.value.code == "INVALID_FILE"


def test_unsupported_format() -> None:
    with pytest.raises(AppError) as exc:
        prepare_image_pages(image_bytes("GIF"), max_pixels=1_000_000)
    assert exc.value.code == "UNSUPPORTED_FORMAT"
    with pytest.raises(AppError) as exc:
        prepare_image_pages(b"not an image", max_pixels=1_000_000)
    assert exc.value.code == "UNSUPPORTED_FORMAT"


def test_corrupt_image() -> None:
    with pytest.raises(AppError) as exc:
        prepare_image_pages(b"\x89PNG\r\n\x1a\ncorrupt", max_pixels=1_000_000)
    assert exc.value.code == "INVALID_FILE"


def test_prepare_single() -> None:
    page = prepare_single(image_bytes("JPEG"), max_pixels=1_000_000, page_number=7)
    assert page.page_number == 7


# ---- review regressions (Phase 5)


def test_pixel_budget_is_exact_not_doubled() -> None:
    # Pillow alone only raises above 2x its limit; 1.5x the budget must be rejected
    with pytest.raises(AppError) as exc:
        prepare_image_pages(image_bytes("PNG", size=(1500, 1000)), max_pixels=1_000_000)
    assert exc.value.code == "INVALID_FILE"
    assert prepare_image_pages(image_bytes("PNG", size=(1000, 1000)), max_pixels=1_000_000)


def test_frame_count_checked_before_any_decoding() -> None:
    data = image_bytes("TIFF", size=(400, 400), frames=12)
    with (
        mock.patch("app.documents.image_extractor._to_png") as to_png,
        pytest.raises(AppError) as exc,
    ):
        prepare_image_pages(data, max_pixels=1_000_000, max_pages=5)
    assert exc.value.code == "DOCUMENT_TOO_MANY_PAGES"
    assert exc.value.details == {"ocr_pages": 12, "limit": 5}
    to_png.assert_not_called()


def test_every_frame_is_pixel_checked() -> None:
    small = Image.new("RGB", (10, 10))
    huge = Image.new("RGB", (2000, 2000))
    buf = io.BytesIO()
    small.save(buf, format="TIFF", save_all=True, append_images=[huge])
    with pytest.raises(AppError) as exc:
        prepare_image_pages(buf.getvalue(), max_pixels=10_000)
    assert exc.value.code == "INVALID_FILE"


def test_prepare_single_reads_first_frame_only() -> None:
    data = image_bytes("TIFF", frames=30)
    with mock.patch(
        "app.documents.image_extractor._to_png", side_effect=lambda im: b"png"
    ) as to_png:
        prepare_single(data, max_pixels=1_000_000)
    assert to_png.call_count == 1


def test_exif_orientation_applied() -> None:
    image = Image.new("RGB", (40, 20), (255, 0, 0))
    exif = Image.Exif()
    exif[0x0112] = 6  # rotate 90 CW on display
    buf = io.BytesIO()
    image.save(buf, format="JPEG", exif=exif)
    page = prepare_image_pages(buf.getvalue(), max_pixels=1_000_000)[0]
    assert (page.width, page.height) == (20, 40)
