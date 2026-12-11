"""Image inputs (D6): JPEG/PNG/BMP/TIFF (multi-page)/WebP -> OCR-ready PNG pages.

Limits are checked BEFORE pixels are decoded: the frame count against the OCR page
limit, then every frame's width x height against MAX_IMAGE_PIXELS (an explicit check:
Pillow's own bomb guard only raises above 2x its global limit and only looks at the first
frame). EXIF orientation is applied (phone photos). DPI hint from image metadata (else
200) feeds OCR heading size_hint.
"""

from __future__ import annotations

import io
import warnings
from dataclasses import dataclass

from PIL import Image, ImageOps

from app.core.exceptions import AppError
from app.documents.safety import sniff_image_format

_ALLOWED = {"jpeg", "png", "bmp", "tiff", "webp"}


@dataclass(frozen=True)
class PreparedPage:
    page_number: int
    png: bytes
    width: int
    height: int
    dpi: int


def _dpi_hint(image: Image.Image) -> int:
    raw = image.info.get("dpi")
    if isinstance(raw, tuple) and raw and raw[0]:
        try:
            dpi = round(float(raw[0]))
        except (TypeError, ValueError):
            return 200
        if 72 <= dpi <= 600:
            return dpi
    return 200


def _to_png(image: Image.Image) -> bytes:
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


def _check_pixels(image: Image.Image, max_pixels: int) -> None:
    width, height = image.size
    if width <= 0 or height <= 0:
        raise AppError("INVALID_FILE", "Corrupted or unreadable image.")
    if width * height > max_pixels:
        raise AppError(
            "INVALID_FILE",
            "Image exceeds the pixel limit.",
            details={"pixels": width * height, "limit": max_pixels},
        )


def image_format(data: bytes) -> str | None:
    """Sniffed format when it is an accepted OCR input, else None."""
    fmt = sniff_image_format(data)
    return fmt if fmt in _ALLOWED else None


def prepare_image_pages(
    data: bytes, max_pixels: int, max_pages: int | None = None, first_only: bool = False
) -> list[PreparedPage]:
    if image_format(data) is None:
        raise AppError("UNSUPPORTED_FORMAT", "Unsupported image format.")
    try:
        with warnings.catch_warnings():
            # our explicit per-frame check below is the guard; Pillow's warning is noise
            warnings.simplefilter("ignore", Image.DecompressionBombWarning)
            image = Image.open(io.BytesIO(data))  # lazy: header only, no pixels decoded
    except Image.DecompressionBombError as exc:
        raise AppError("INVALID_FILE", "Image exceeds the pixel limit.") from exc
    except Exception as exc:
        raise AppError("INVALID_FILE", "Corrupted or unreadable image.") from exc
    try:
        frames = 1 if first_only else int(getattr(image, "n_frames", 1))
        if max_pages is not None and frames > max_pages:
            raise AppError(
                "DOCUMENT_TOO_MANY_PAGES",
                f"{frames} pages need OCR (limit {max_pages}).",
                details={"ocr_pages": frames, "limit": max_pages},
            )
        dpi = _dpi_hint(image)
        pages: list[PreparedPage] = []
        for index in range(frames):
            try:
                if frames > 1:
                    image.seek(index)
                _check_pixels(image, max_pixels)
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore", Image.DecompressionBombWarning)
                    image.load()
                frame = ImageOps.exif_transpose(image).convert("RGB")
            except AppError:
                raise
            except Image.DecompressionBombError as exc:
                raise AppError("INVALID_FILE", "Image exceeds the pixel limit.") from exc
            except Exception as exc:
                raise AppError("INVALID_FILE", "Corrupted or unreadable image.") from exc
            pages.append(
                PreparedPage(
                    page_number=index + 1,
                    png=_to_png(frame),
                    width=frame.width,
                    height=frame.height,
                    dpi=dpi,
                )
            )
        return pages
    finally:
        image.close()


def prepare_single(data: bytes, max_pixels: int, page_number: int = 1) -> PreparedPage:
    """One image (e.g. a DOCX embedded asset) -> one OCR-ready page (first frame)."""
    page = prepare_image_pages(data, max_pixels, first_only=True)[0]
    return PreparedPage(page_number, page.png, page.width, page.height, page.dpi)


def image_size(data: bytes) -> tuple[int, int] | None:
    """(width, height) from the header only; None when unreadable."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as image:
                return image.size
    except Exception:
        return None
