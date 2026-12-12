"""PP-StructureV3 -> Document IR adapter (ARCHITECTURE §5.3, coded from docs/paddle-notes.md).

The ONLY module importing paddleocr/paddlex/paddle (imports are function-local so the
mapping logic is testable without paddle, against recorded results in tests/fixtures/paddle/).
Never returns paddle objects; NumPy values are converted to Python types here.
"""

from __future__ import annotations

import gc
import io
import logging
import os
import statistics
from collections import OrderedDict
from collections.abc import Mapping
from typing import Any

from lxml import etree

from app.documents import ir
from app.documents.pdf import layout
from app.engines.base import OcrPageOptions, OcrPageResult
from app.engines.paddle import languages
from app.engines.paddle.models import PaddleInitConfig

logger = logging.getLogger(__name__)

OCR_BOX_TO_FONT_RATIO = 1.13  # measured, paddle-notes §5.1 (DejaVu Sans, 24-52 px)

_TEXT_LABELS = frozenset(
    {"text", "abstract", "content", "reference", "reference_content", "aside_text"}
)
_CAPTION_LABELS = frozenset({"figure_title", "figure_table_chart_title"})
_IMAGE_LABELS = frozenset({"image", "chart", "seal"})
_HEADER_LABELS = frozenset({"header", "header_image"})
_FOOTER_LABELS = frozenset({"footer", "footer_image", "number"})


def _py(value: Any) -> Any:
    """NumPy scalars/arrays -> Python types (never leak numpy into the IR)."""
    if hasattr(value, "tolist"):
        return value.tolist()
    if hasattr(value, "item"):
        return value.item()
    return value


def _block_dict(block: Any) -> dict[str, Any]:
    """LayoutBlock.to_dict() returns raw __dict__ (label/content/bbox); recorded JSON
    uses block_label/block_content/block_bbox. Normalize both to the JSON names."""
    if isinstance(block, dict):
        raw = block
    elif hasattr(block, "to_dict"):
        raw = block.to_dict()
    else:
        raw = vars(block)
    return {
        "block_label": raw.get("block_label", raw.get("label")),
        "block_content": raw.get("block_content", raw.get("content")),
        "block_bbox": raw.get("block_bbox", raw.get("bbox")),
        "block_id": raw.get("block_id", raw.get("index")),
        "block_order": raw.get("block_order", raw.get("order_index")),
    }


def _as_plain(res: Any) -> dict[str, Any]:
    """Live LayoutParsingResultV2 (dict subclass, LayoutBlock items) or recorded JSON."""
    root: Any = res
    if not isinstance(root, Mapping) and hasattr(root, "json"):
        root = root.json
    if isinstance(root, Mapping) and "res" in root and "parsing_res_list" not in root:
        root = root["res"]
    out = dict(root)
    out["parsing_res_list"] = [_block_dict(block) for block in out.get("parsing_res_list", [])]
    return out


def _or_none(value: Any, default: Any) -> Any:
    """None-safe default: `x or default` is invalid for NumPy arrays (ambiguous truth)."""
    return default if value is None else value


def _bbox(block: Mapping[str, Any]) -> tuple[float, float, float, float]:
    raw = _py(_or_none(block.get("block_bbox"), [0, 0, 0, 0]))
    return float(raw[0]), float(raw[1]), float(raw[2]), float(raw[3])


def _lines_scores(root: Mapping[str, Any]) -> tuple[list[list[float]], list[float]]:
    ocr = _or_none(root.get("overall_ocr_res"), {})
    boxes = _py(_or_none(ocr.get("rec_boxes"), []))
    scores = [float(s) for s in _py(_or_none(ocr.get("rec_scores"), []))]
    lines = [[float(v) for v in box] for box in boxes]
    return lines, scores


def _center_inside(box: list[float], bbox: tuple[float, float, float, float]) -> bool:
    cx = (box[0] + box[2]) / 2
    cy = (box[1] + box[3]) / 2
    return bbox[0] <= cx <= bbox[2] and bbox[1] <= cy <= bbox[3]


def _block_confidence(
    bbox: tuple[float, float, float, float], lines: list[list[float]], scores: list[float]
) -> float | None:
    inside = [s for box, s in zip(lines, scores, strict=True) if _center_inside(box, bbox)]
    return sum(inside) / len(inside) if inside else None


def _size_hint(
    bbox: tuple[float, float, float, float], lines: list[list[float]], dpi: int
) -> float:
    heights = [box[3] - box[1] for box in lines if _center_inside(box, bbox)]
    height_px = statistics.median(heights) if heights else (bbox[3] - bbox[1])
    return height_px / OCR_BOX_TO_FONT_RATIO * 72.0 / dpi


def _iou(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    ix0, iy0 = max(a[0], b[0]), max(a[1], b[1])
    ix1, iy1 = min(a[2], b[2]), min(a[3], b[3])
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    inter = (ix1 - ix0) * (iy1 - iy0)
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def _table_confidence(
    bbox: tuple[float, float, float, float], root: Mapping[str, Any]
) -> float | None:
    best_iou = 0.0
    best: Mapping[str, Any] | None = None
    for entry in root.get("table_res_list", []):
        cells = _py(_or_none(entry.get("cell_box_list"), []))
        if not cells:
            continue
        xs0 = min(c[0] for c in cells)
        ys0 = min(c[1] for c in cells)
        xs1 = max(c[2] for c in cells)
        ys1 = max(c[3] for c in cells)
        iou = _iou(bbox, (xs0, ys0, xs1, ys1))
        if iou > best_iou:
            best_iou, best = iou, entry
    if best is None or best_iou < 0.5:
        return None
    scores = [
        float(s)
        for s in _py(_or_none(_or_none(best.get("table_ocr_pred"), {}).get("rec_scores"), []))
    ]
    return sum(scores) / len(scores) if scores else None


_MAX_SPAN = 64  # model output is untrusted: a huge colspan must not blow up the grid


def _span(value: str | None) -> int:
    try:
        return max(1, min(_MAX_SPAN, int(value or 1)))
    except ValueError:
        return 1


def _html_table(html: str, meta: ir.BlockMeta) -> ir.Table | None:
    """None when the region holds no parsable table (caller keeps its text)."""
    if not html.strip():
        return None
    # HTMLParser: no external resource loading; libxml2 HTML defaults don't expand entities
    # encoding="utf-8" is required: libxml2's HTML parser assumes ISO-8859-1 for bytes without
    # a <meta charset>, which turned every accent in OCR tables into mojibake ("é" -> "Ã©")
    parser = etree.HTMLParser(no_network=True, recover=True, huge_tree=False, encoding="utf-8")
    try:
        root = etree.fromstring(html.encode("utf-8"), parser=parser)
    except etree.LxmlError:
        return None
    if root is None:
        return None
    rows: list[list[ir.Cell]] = []
    for tr in root.iter("tr"):
        cells: list[ir.Cell] = []
        for td in tr:
            if td.tag not in ("td", "th"):
                continue
            text = "".join(str(t) for t in td.itertext()).strip()
            blocks: list[ir.Block] = []
            if text:
                for part in text.split("\n"):
                    if part.strip():
                        blocks.append(ir.Paragraph(meta=meta, inlines=[ir.Text(text=part.strip())]))
            cells.append(
                ir.Cell(
                    blocks=blocks,
                    colspan=_span(td.get("colspan")),
                    rowspan=_span(td.get("rowspan")),
                    is_header=td.tag == "th",
                )
            )
        if cells:
            rows.append(cells)
    if not rows:
        return None
    return ir.Table(meta=meta, rows=rows)


def _crop_asset(
    page_png: bytes | None,
    bbox: tuple[float, float, float, float],
    asset_id: str,
    page_number: int,
) -> ir.Asset | None:
    if page_png is None:
        return None
    from PIL import Image

    with Image.open(io.BytesIO(page_png)) as image:
        x0 = max(0, min(image.width, int(bbox[0])))
        y0 = max(0, min(image.height, int(bbox[1])))
        x1 = max(0, min(image.width, int(bbox[2])))
        y1 = max(0, min(image.height, int(bbox[3])))
        if x1 - x0 < 2 or y1 - y0 < 2:  # missing/degenerate box: nothing to crop
            return None
        crop = image.convert("RGB").crop((x0, y0, x1, y1))
        out = io.BytesIO()
        crop.save(out, format="PNG")
    return ir.Asset(id=asset_id, format="png", data=out.getvalue(), page_number=page_number)


def _text_of(block: Mapping[str, Any]) -> str:
    return str(block.get("block_content") or "").strip()


def _plain_text(html: str) -> str:
    """Text of an unparsable table region (tags dropped, never rendered as HTML)."""
    try:
        root = etree.fromstring(
            html.encode("utf-8"),
            parser=etree.HTMLParser(no_network=True, recover=True, encoding="utf-8"),
        )
    except etree.LxmlError:
        return ""
    if root is None:
        return ""
    return " ".join(" ".join(str(t) for t in root.itertext()).split())


_RunItem = tuple[layout.Marker, float, str, float | None]


def _list_items(block_lines: list[str], x0: float, confidence: float | None) -> list[_RunItem]:
    """A text block whose first line carries a list marker -> one item per marked line.

    PP-StructureV3 often returns a whole list as one block; lines without a marker continue
    the previous item (wrapped item text)."""
    lines = [ln.strip() for ln in block_lines if ln.strip()]
    if not lines or layout.list_marker(lines[0]) is None:
        return []
    items: list[_RunItem] = []
    for line in lines:
        marker = layout.list_marker(line)
        if marker is not None:
            items.append((marker, x0, line, confidence))
        else:
            m, x, text, conf = items[-1]
            items[-1] = (m, x, join_ocr_lines([text, line]), conf)
    return items


def _no_space_script(ch: str) -> bool:
    """CJK scripts and punctuation: wrapped lines join with no separator (Paddle's own join
    is right there)."""
    code = ord(ch)
    return (
        0x2E80 <= code <= 0x9FFF  # CJK radicals, punctuation, kana, Han
        or 0xAC00 <= code <= 0xD7AF  # Hangul syllables
        or 0xF900 <= code <= 0xFAFF  # CJK compatibility ideographs
        or 0xFF00 <= code <= 0xFFEF  # full-width forms
        or code >= 0x20000  # Han extensions
    )


_HYPHENS = "-\u00ad\u2010"


def join_ocr_lines(lines: list[str]) -> str:
    """Join recognized lines of one block: a space at each wrap (PP-StructureV3 joins them
    with nothing, gluing words: "progressé" + "de" -> "progresséde"), no separator inside
    CJK text, and the PDF path's de-hyphenation (hyphen before a lowercase start)."""
    out = ""
    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        if not out:
            out = line
        elif out[-1] in _HYPHENS and line[0].islower():
            out = out[:-1] + line
        elif _no_space_script(out[-1]) or _no_space_script(line[0]):
            out += line
        else:
            out += " " + line
    return out


def _region_lines(
    bbox: tuple[float, float, float, float],
    ocr_boxes: list[list[float]],
    ocr_texts: list[str],
) -> list[str]:
    """Recognized lines whose centre lies in the region, in Paddle's line order."""
    return [
        text.strip()
        for box, text in zip(ocr_boxes, ocr_texts, strict=False)
        if text.strip() and _center_inside(box, bbox)
    ]


def _block_lines(
    content: str,
    bbox: tuple[float, float, float, float],
    ocr_boxes: list[list[float]],
    ocr_texts: list[str],
) -> list[str] | None:
    """The block's recognized lines (in Paddle's line order) when they reproduce the block
    content exactly up to whitespace — the only case where re-joining is safe; else None
    (the block content is then kept as Paddle produced it)."""
    inside = _region_lines(bbox, ocr_boxes, ocr_texts)
    if len(inside) < 2:
        return None

    def squash(value: str) -> str:
        return "".join(value.split())

    return inside if squash("".join(inside)) == squash(content) else None


def _overlap(a0: float, a1: float, b0: float, b1: float) -> float:
    return min(a1, b1) - max(a0, b0)


def _orphan_regions(
    parsing: list[dict[str, Any]],
    lines: list[list[float]],
    ocr_texts: list[str],
    scores: list[float],
) -> list[tuple[int, dict[str, Any]]]:
    """Recognized lines outside every layout block, grouped into regions.

    The layout detector sometimes misses whole areas (a handwritten livret page got no block at
    all, so its 26 recognized lines, the child's name included, vanished). Every such line is
    kept, junk included: losing real text is worse than a few noisy lines. Returns
    (insertion index in ``parsing``, pseudo-block) pairs in reading order.
    """
    bboxes = [_bbox(block) for block in parsing]
    contents = [_text_of(block) for block in parsing]
    orphans: list[int] = []
    for index, (box, text) in enumerate(zip(lines, ocr_texts, strict=False)):
        if not text.strip() or any(_center_inside(box, bb) for bb in bboxes):
            continue
        # already rendered by a block it overlaps (its centre just falls outside): skip
        if any(
            _overlap(box[0], box[2], bb[0], bb[2]) > 0
            and _overlap(box[1], box[3], bb[1], bb[3]) > 0
            and text.strip() in content
            for bb, content in zip(bboxes, contents, strict=True)
        ):
            continue
        orphans.append(index)
    if not orphans:
        return []

    heights = sorted(lines[i][3] - lines[i][1] for i in orphans)
    unit = max(heights[len(heights) // 2], 1.0)
    parent = list(range(len(orphans)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for a in range(len(orphans)):
        for b in range(a + 1, len(orphans)):
            la, lb = lines[orphans[a]], lines[orphans[b]]
            vgap = -_overlap(la[1], la[3], lb[1], lb[3])
            hgap = -_overlap(la[0], la[2], lb[0], lb[2])
            if vgap <= 1.5 * unit and hgap <= unit:
                parent[find(a)] = find(b)
    groups: dict[int, list[int]] = {}
    for k, index in enumerate(orphans):
        groups.setdefault(find(k), []).append(index)

    page_width = max(box[2] for box in lines)
    regions: list[tuple[int, float, float, dict[str, Any]]] = []
    for members in groups.values():
        # reading order inside the region: rows by vertical position, left to right in a row
        members.sort(key=lambda i: (lines[i][1] + lines[i][3]) / 2)
        rows: list[list[int]] = []
        for i in members:
            cy = (lines[i][1] + lines[i][3]) / 2
            if rows and lines[rows[-1][0]][1] <= cy <= lines[rows[-1][0]][3]:
                rows[-1].append(i)
            else:
                rows.append([i])
        ordered = [i for row in rows for i in sorted(row, key=lambda i: lines[i][0])]
        x0 = min(lines[i][0] for i in ordered)
        y0 = min(lines[i][1] for i in ordered)
        x1 = max(lines[i][2] for i in ordered)
        y1 = max(lines[i][3] for i in ordered)
        # before the first block that follows the region: below it in the same column, or
        # in a column to its right and not entirely above it (a page title is not "after")
        position = len(parsing)
        for k, bb in enumerate(bboxes):
            below_same_column = _overlap(x0, x1, bb[0], bb[2]) > 0 and bb[1] >= y0
            right_not_above = bb[0] >= x1 and bb[3] > y0
            if below_same_column or right_not_above:
                position = k
                break
        pseudo = {
            "block_label": "_orphan_text",
            "block_bbox": [x0, y0, x1, y1],
            "lines": [ocr_texts[i].strip() for i in ordered],
            "confidence": sum(scores[i] for i in ordered) / len(ordered) if scores else None,
        }
        column = x0 // (page_width / 2) if page_width > 0 else 0.0
        regions.append((position, column, y0, pseudo))
    regions.sort(key=lambda r: (r[0], r[1], r[2]))
    return [(position, pseudo) for position, _, _, pseudo in regions]


def adapt_page(
    res: Any,
    page_png: bytes | None,
    page_number: int,
    dpi: int,
    formula_enabled: bool,
) -> OcrPageResult:
    """Map one PP-StructureV3 page result to IR blocks (list order = reading order)."""
    root = _as_plain(res)
    lines, scores = _lines_scores(root)
    ocr = _or_none(root.get("overall_ocr_res"), {})
    ocr_texts = [str(t) for t in _py(_or_none(ocr.get("rec_texts"), []))]
    mean_confidence = sum(scores) / len(scores) if scores else None
    blocks: list[ir.Block] = []
    assets: list[ir.Asset] = []
    warnings: list[ir.ConversionWarning] = []

    # pending run of consecutive list-like items: (marker, x0, item text, confidence)
    run: list[_RunItem] = []

    def build_list(items: list[_RunItem]) -> list[ir.Block]:
        values = layout.sequence_values([it[0] for it in items]) or [it[0].value for it in items]
        depths = layout.indent_depths([it[1] for it in items])
        roots: list[ir.Block] = []
        stack: list[tuple[int, ir.ListBlock]] = []
        for (marker, x0, content, confidence), value in zip(items, values, strict=True):
            depth = depths[x0]
            meta = ir.BlockMeta(source="ocr", page_number=page_number, confidence=confidence)
            text = content[marker.length :].strip()
            item = ir.ListItem(blocks=[ir.Paragraph(meta=meta, inlines=[ir.Text(text=text)])])
            while stack and stack[-1][0] > depth:
                stack.pop()
            if stack and stack[-1][0] == depth and stack[-1][1].ordered == marker.ordered:
                stack[-1][1].items.append(item)
                continue
            if stack and stack[-1][0] == depth:
                stack.pop()
            new_list = ir.ListBlock(meta=meta, ordered=marker.ordered, start=value, items=[item])
            if stack:
                parent = stack[-1][1]
                if parent.items:
                    parent.items[-1].blocks.append(new_list)
                else:
                    parent.items.append(ir.ListItem(blocks=[new_list]))
            else:
                roots.append(new_list)
            stack.append((depth, new_list))
        return roots

    def flush_run() -> None:
        if not run:
            return
        items = list(run)
        run.clear()
        if layout.is_marker_sequence([it[0] for it in items]):
            blocks.extend(build_list(items))
            return
        # not a sequence: bullet/decimal segments stay lists, lone letter/roman
        # candidates ("M. Dupont ...") become paragraphs (same rule as the PDF path)
        segment: list[_RunItem] = []
        for item in items:
            if item[0].kind in ("letter", "roman"):
                if segment:
                    blocks.extend(build_list(segment))
                    segment = []
                meta = ir.BlockMeta(source="ocr", page_number=page_number, confidence=item[3])
                blocks.append(ir.Paragraph(meta=meta, inlines=[ir.Text(text=item[2])]))
            else:
                segment.append(item)
        if segment:
            blocks.extend(build_list(segment))

    parsing: list[dict[str, Any]] = list(root.get("parsing_res_list", []))
    merged: list[dict[str, Any]] = []
    orphan_regions = _orphan_regions(parsing, lines, ocr_texts, scores)
    cursor = 0
    for index, block in enumerate(parsing):
        while cursor < len(orphan_regions) and orphan_regions[cursor][0] == index:
            merged.append(orphan_regions[cursor][1])
            cursor += 1
        merged.append(block)
    merged.extend(pseudo for _, pseudo in orphan_regions[cursor:])

    for block in merged:
        label = str(block.get("block_label") or "")
        if label == "_orphan_text":
            # text the layout detector missed (handwriting, form fields): one line per line
            flush_run()
            meta = ir.BlockMeta(
                source="ocr", page_number=page_number, confidence=block["confidence"]
            )
            blocks.append(
                ir.Paragraph(meta=meta, inlines=ir.lines_to_inlines("\n".join(block["lines"])))
            )
            continue
        bbox = _bbox(block)
        content = _text_of(block)
        block_lines = content.split("\n")
        if label not in ("table", "formula", "algorithm"):
            rejoined = _block_lines(content, bbox, lines, ocr_texts)
            if rejoined is not None:
                block_lines = rejoined
                content = join_ocr_lines(rejoined)
        confidence = _block_confidence(bbox, lines, scores)
        meta = ir.BlockMeta(source="ocr", page_number=page_number, confidence=confidence)

        if label not in _TEXT_LABELS:
            flush_run()

        if label == "doc_title":
            # semantic title: pinned to H1 (no size_hint -> never re-ranked by size);
            # size-ranked headings then start at H2 (headings.assign_heading_levels)
            blocks.append(ir.Heading(meta=meta, level=1, inlines=[ir.Text(text=content)]))
        elif label == "paragraph_title":
            blocks.append(
                ir.Heading(
                    meta=meta,
                    level=2,
                    inlines=[ir.Text(text=content)],
                    size_hint=_size_hint(bbox, lines, dpi),
                )
            )
        elif label in _TEXT_LABELS:
            items = _list_items(block_lines, bbox[0], confidence)
            if items:
                run.extend(items)
            else:
                flush_run()
                if content:
                    blocks.append(ir.Paragraph(meta=meta, inlines=[ir.Text(text=content)]))
        elif label in _CAPTION_LABELS or label == "formula_number" or label == "footnote":
            if content:
                blocks.append(ir.Paragraph(meta=meta, inlines=[ir.Text(text=content)]))
        elif label == "algorithm":
            blocks.append(ir.CodeBlock(meta=meta, text=content))
        elif label == "table":
            table = _html_table(content, meta)
            if table is None:
                warnings.append(
                    ir.ConversionWarning(
                        ir.UNSUPPORTED_REGION,
                        "Table region could not be parsed; kept as text.",
                        page_number=page_number,
                    )
                )
                text = _plain_text(content)
                if text:
                    blocks.append(ir.Paragraph(meta=meta, inlines=[ir.Text(text=text)]))
            else:
                table_conf = _table_confidence(bbox, root)
                if table_conf is not None:
                    table.meta.confidence = table_conf
                blocks.append(table)
        elif label in _IMAGE_LABELS:
            asset = _crop_asset(
                page_png, bbox, f"img_p{page_number}_{len(assets) + 1:03d}", page_number
            )
            # text inside a picture region (ID cards, forms, stamps, a footer read as an
            # image) is not prose: keep one recognized line per line, never one run-on blob
            region = _region_lines(bbox, lines, ocr_texts)
            ocr_text = "\n".join(region) if len(region) >= 2 else (content or None)
            if asset is not None:
                assets.append(asset)
                blocks.append(ir.Image(meta=meta, asset_id=asset.id, alt="", ocr_text=ocr_text))
            elif ocr_text:
                blocks.append(ir.Paragraph(meta=meta, inlines=ir.lines_to_inlines(ocr_text)))
        elif label == "formula":
            if formula_enabled and content:
                blocks.append(ir.Formula(meta=meta, kind="latex", content=content))
            else:
                warnings.append(
                    ir.ConversionWarning(
                        ir.UNSUPPORTED_REGION,
                        "Formula region kept as image (formula recognition disabled).",
                        page_number=page_number,
                    )
                )
                asset = _crop_asset(
                    page_png, bbox, f"img_p{page_number}_{len(assets) + 1:03d}", page_number
                )
                if asset is not None:
                    assets.append(asset)
                    blocks.append(ir.Image(meta=meta, asset_id=asset.id, alt=""))
        elif label in _HEADER_LABELS:
            blocks.append(
                ir.Header(
                    meta=meta, blocks=[ir.Paragraph(meta=meta, inlines=[ir.Text(text=content)])]
                )
            )
        elif label in _FOOTER_LABELS:
            blocks.append(
                ir.Footer(
                    meta=meta, blocks=[ir.Paragraph(meta=meta, inlines=[ir.Text(text=content)])]
                )
            )
        else:
            logger.warning("ocr_unknown_label: %s", label)
            warnings.append(
                ir.ConversionWarning(
                    ir.UNSUPPORTED_REGION,
                    f"Unsupported region type kept as text: {label}.",
                    page_number=page_number,
                )
            )
            if content:
                blocks.append(ir.Paragraph(meta=meta, inlines=[ir.Text(text=content)]))
    flush_run()

    return OcrPageResult(
        blocks=blocks, assets=assets, mean_confidence=mean_confidence, warnings=warnings
    )


# ---------------------------------------------------------------- engine side


def validate_options(options: OcrPageOptions, init: PaddleInitConfig) -> None:
    from app.core.exceptions import AppError

    if not languages.is_supported(options.language):
        raise AppError("UNSUPPORTED_LANGUAGE", f"Unsupported language: {options.language}.")
    pairs = [
        (
            options.use_doc_orientation_classify,
            init.enable_orientation,
            "use_doc_orientation_classify",
        ),
        (options.use_doc_unwarping, init.enable_unwarping, "use_doc_unwarping"),
        (options.use_table_recognition, init.enable_tables, "use_table_recognition"),
        (options.use_formula_recognition, init.enable_formula, "use_formula_recognition"),
    ]
    for requested, enabled, name in pairs:
        if requested is True and not enabled:
            raise AppError("INVALID_OPTIONS", f"{name} is disabled on this server.")
    if (
        options.text_rec_score_thresh is not None
        and not 0.0 <= options.text_rec_score_thresh <= 1.0
    ):
        raise AppError("INVALID_OPTIONS", "text_rec_score_thresh must be within [0, 1].")


def build_pipeline(language: str, init: PaddleInitConfig) -> Any:
    os.environ["PADDLE_PDX_CACHE_HOME"] = init.model_dir
    from paddleocr import PPStructureV3

    return PPStructureV3(
        lang=languages.to_paddle(language),
        device=init.device,
        cpu_threads=init.cpu_threads,
        use_table_recognition=init.enable_tables,
        use_formula_recognition=init.enable_formula,
        use_doc_orientation_classify=init.enable_orientation,
        use_doc_unwarping=init.enable_unwarping,
    )


class PipelineCache:
    """Per-worker LRU of pipelines keyed by model set (det, rec): fr/de/es... share one
    pipeline, so do ru/uk. Paddle does not return native memory on eviction (measured),
    so `evictions` lets the worker ask to be recycled once its lease ends."""

    def __init__(self, init: PaddleInitConfig) -> None:
        self._init = init
        self._cache: OrderedDict[tuple[str, str], Any] = OrderedDict()
        self.evictions = 0

    def get(self, language: str) -> Any:
        key = languages.model_key(language)
        if key in self._cache:
            self._cache.move_to_end(key)
            return self._cache[key]
        pipeline = build_pipeline(languages.to_paddle(language), self._init)
        self._cache[key] = pipeline
        while len(self._cache) > self._init.max_loaded_languages:
            _, evicted = self._cache.popitem(last=False)
            del evicted
            gc.collect()
            self.evictions += 1
        return pipeline


def predict_page(pipeline: Any, png: bytes, options: OcrPageOptions) -> Any:
    import numpy as np
    from PIL import Image

    rgb = np.array(Image.open(io.BytesIO(png)).convert("RGB"))
    bgr = np.ascontiguousarray(rgb[:, :, ::-1])  # PaddleX expects BGR (Phase 0 §9)
    kwargs: dict[str, Any] = {}
    for name in (
        "use_doc_orientation_classify",
        "use_doc_unwarping",
        "use_table_recognition",
        "use_formula_recognition",
        "text_rec_score_thresh",
    ):
        value = getattr(options, name)
        if value is not None:
            kwargs[name] = value
    return next(iter(pipeline.predict(bgr, **kwargs)))


def preprocessed_png(res: Any) -> bytes | None:
    """Page image the boxes refer to when orientation/unwarping ran: PP-StructureV3
    reports coordinates on the *preprocessed* image (`doc_preprocessor_res.output_img`,
    same BGR order as the input), so crops must come from it. None when no
    preprocessing ran (boxes refer to the PNG that was sent)."""
    settings = res.get("model_settings") if isinstance(res, Mapping) else None
    if not isinstance(settings, Mapping) or not settings.get("use_doc_preprocessor"):
        return None
    pre = res.get("doc_preprocessor_res")
    image = pre.get("output_img") if isinstance(pre, Mapping) else None
    if image is None:
        return None
    from PIL import Image

    out = io.BytesIO()
    Image.fromarray(image[:, :, ::-1]).save(out, format="PNG")
    return out.getvalue()
