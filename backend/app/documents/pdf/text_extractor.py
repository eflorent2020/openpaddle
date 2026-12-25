"""PDF native text-layer extraction -> Document IR (PROMPT §3.2 / ARCHITECTURE §5.2).

Hybrid per page: the classifier decides text vs OCR; this module extracts the native pages
(pdfplumber characters + pypdfium2 images) and returns the OCR page list for the engine
(Phase 5). Per native page:

1. tables (pdfplumber finder) are located first; their characters leave the text flow;
2. the remaining characters become lines and reading-order flows (layout.build_flows):
   full-width regions and, when a real gutter exists, left then right columns;
3. lines repeated in the top/bottom bands (digits ignored, so "Page 3" matches "Page 4")
   become Header/Footer blocks; superscript marks with a matching note at the bottom of the
   page become footnotes;
4. flows become headings, lists and paragraphs; tables and images are placed by position.

Heading levels are assigned document-wide (app.documents.headings) after assembly.
Deterministic heuristics only.
"""

from __future__ import annotations

import io
import math
import re
import time
from collections import Counter
from dataclasses import dataclass, field

import pdfplumber
import pypdfium2 as pdfium

from app.core.exceptions import AppError
from app.documents import ir
from app.documents.headings import assign_heading_levels
from app.documents.pdf import layout, tables, text_repair
from app.documents.pdf.classifier import PdfClassification, PdfOptions, classify_pdf, open_pdf
from app.documents.pdf.rasterizer import raster_dimensions

_BAND_FRACTION = 0.08
_HEADER_FOOTER_PAGE_RATIO = 0.60
_DIGITS = re.compile(r"\d+")
_FOOTNOTE_ZONE = 0.55  # footnotes sit in the lower 45% of the page
_IMAGE_MIN_COVERAGE = 0.005  # smaller: icons, bullets, rules
_IMAGE_MAX_COVERAGE = 0.90  # larger on a text page: a background or watermark


@dataclass
class PdfResult:
    document: ir.Document
    ocr_pages: list[int] = field(default_factory=list)


@dataclass
class _Placed:
    """A table or image with its position, to be placed into a flow."""

    top: float
    x0: float
    x1: float
    block: ir.Block


@dataclass
class _NativePage:
    number: int
    height: float
    width: float
    flows: list[layout.Flow]
    gutter: float | None
    objects: list[_Placed]


def _check_deadline(deadline: float | None) -> None:
    if deadline is not None and time.monotonic() > deadline:
        raise AppError("OCR_TIMEOUT", "Conversion timed out.")


def _band_key(text: str) -> str:
    """Header/footer identity: normalized text with digit runs ignored ("Page 3 / 12")."""
    return _DIGITS.sub("#", layout.normalize_text(text))


def _detect_headers_footers(pages: list[_NativePage]) -> tuple[dict[str, str], dict[str, str]]:
    """Band keys repeated on >= 60% of native pages (>= 2) -> {key: first text seen}."""
    if len(pages) < 2:
        return {}, {}
    top_counts: Counter[str] = Counter()
    bottom_counts: Counter[str] = Counter()
    first_text: dict[tuple[str, str], str] = {}
    for page in pages:
        seen_top: set[str] = set()
        seen_bottom: set[str] = set()
        for flow in page.flows:
            for line in flow.lines:
                text = layout.normalize_text(line.text)
                if not text:
                    continue
                key = _band_key(text)
                if line.top <= _BAND_FRACTION * page.height:
                    seen_top.add(key)
                    first_text.setdefault(("top", key), text)
                elif line.bottom >= (1 - _BAND_FRACTION) * page.height:
                    seen_bottom.add(key)
                    first_text.setdefault(("bottom", key), text)
        top_counts.update(seen_top)
        bottom_counts.update(seen_bottom)
    threshold = max(2, math.ceil(_HEADER_FOOTER_PAGE_RATIO * len(pages)))
    headers = {k: first_text[("top", k)] for k, c in top_counts.items() if c >= threshold}
    footers = {k: first_text[("bottom", k)] for k, c in bottom_counts.items() if c >= threshold}
    return headers, footers


# A line that is only a page number ("3", "Page 3", "p. 3", "3 / 12", "- 3 -"): page
# furniture even on a single-page document, where repetition cannot be measured.
_PAGE_NUMBER = re.compile(
    r"^[-–—\s]*(?:page|p\.|pag\.|seite|página)?\s*\d{1,4}\s*(?:(?:/|sur|of|de|von)\s*\d{1,4})?[-–—\s]*$",
    re.IGNORECASE,
)


def _remove_band_lines(page: _NativePage, headers: dict[str, str], footers: dict[str, str]) -> bool:
    """Drop repeated header/footer lines and standalone page numbers in the bands.
    Returns True when a page-number line was removed (reported as a removed footer)."""
    removed_number = False
    for flow in page.flows:
        kept: list[layout.Line] = []
        for line in flow.lines:
            in_top = line.top <= _BAND_FRACTION * page.height
            in_bottom = line.bottom >= (1 - _BAND_FRACTION) * page.height
            key = _band_key(line.text)
            if (in_top and key in headers) or (in_bottom and key in footers):
                continue
            if (in_top or in_bottom) and _PAGE_NUMBER.match(layout.normalize_text(line.text)):
                removed_number = True
                continue
            kept.append(line)
        flow.lines = kept
    page.flows = [flow for flow in page.flows if flow.lines]
    return removed_number


_LEADING_NUMBER = re.compile(r"^\s*(\d{1,3})\s?")


def _sup_numbers(line: layout.Line) -> list[str]:
    numbers: list[str] = []
    for run in line.runs:
        mark = run.text.strip()
        if run.sup and mark:
            numbers.extend(p for p in re.split(r"[,\s]+", mark) if p.isdigit())
    return numbers


def _extract_footnotes(
    page: _NativePage, body_mode: float, next_id: int
) -> tuple[dict[str, str], list[ir.Footnote], int]:
    """Footnotes of one page: notes at the bottom whose number matches a superscript mark
    in the text above. Returns ({mark: footnote id}, Footnote blocks, next free id); the
    note lines are removed from the flows."""
    zone_top = _FOOTNOTE_ZONE * page.height
    refs: set[str] = set()
    for flow in page.flows:
        for line in flow.lines:
            refs.update(_sup_numbers(line))
    if not refs:
        return {}, [], next_id

    def note_number(line: layout.Line) -> str | None:
        if line.top < zone_top or (body_mode and line.size > 0.92 * body_mode):
            return None
        first = next((r for r in line.runs if r.text.strip()), None)
        if first is None:
            return None
        match = _LEADING_NUMBER.match(first.text)
        if match and match.group(1) in refs:
            return match.group(1)
        return None

    ids: dict[str, str] = {}
    notes: list[ir.Footnote] = []
    for flow in page.flows:
        start = next((i for i, ln in enumerate(flow.lines) if note_number(ln)), None)
        if start is None:
            continue
        kept = flow.lines[:start]
        current: tuple[str, list[layout.Line]] | None = None
        groups: list[tuple[str, list[layout.Line]]] = []
        for line in flow.lines[start:]:
            number = note_number(line)
            if number is not None:
                current = (number, [line])
                groups.append(current)
            elif current is not None and (not body_mode or line.size <= 0.92 * body_mode):
                current[1].append(line)
            else:
                kept.append(line)
        flow.lines = kept
        for number, lines in groups:
            first = lines[0]
            runs = list(first.runs)
            match = _LEADING_NUMBER.match("".join(r.text for r in runs))
            strip = layout.Marker("decimal", int(number), match.end() if match else 0)
            stripped_first = layout.Line(
                layout.strip_marker(runs, strip),
                first.x0,
                first.x1,
                first.top,
                first.bottom,
                first.size,
                first.bold,
            )
            note_id = str(next_id)
            next_id += 1
            ids[number] = note_id
            notes.append(
                ir.Footnote(
                    meta=ir.BlockMeta(source="native", page_number=page.number),
                    id=note_id,
                    blocks=[layout.make_paragraph([stripped_first, *lines[1:]], page.number)],
                )
            )
    page.flows = [flow for flow in page.flows if flow.lines]
    return ids, notes, next_id


def _page_images(
    pdf: pdfium.PdfDocument,
    number: int,
    height: float,
    found: list[tables.FoundTable],
    assets: list[ir.Asset],
    warnings: list[ir.ConversionWarning],
) -> list[_Placed]:
    """Embedded images of a native page as Image blocks + PNG assets (decorations and
    full-page backgrounds skipped)."""
    page = pdf[number - 1]
    width, _ = page.get_size()
    area = width * height
    placed: list[_Placed] = []
    for obj in page.get_objects(filter=(pdfium.raw.FPDF_PAGEOBJ_IMAGE,)):
        left, bottom, right, top = obj.get_bounds()
        coverage = max(0.0, right - left) * max(0.0, top - bottom) / area if area else 0.0
        if not (_IMAGE_MIN_COVERAGE <= coverage <= _IMAGE_MAX_COVERAGE):
            continue
        y_top, y_bottom = height - top, height - bottom
        if any(tables.inside_bbox(y_top, y_bottom, left, right, t.bbox) for t in found):
            continue
        try:
            image = obj.get_bitmap(render=True).to_pil()
            if image.mode not in ("RGB", "L"):
                image = image.convert("RGB")
            buf = io.BytesIO()
            image.save(buf, format="PNG")
        except Exception:  # an unreadable image never fails the conversion
            warnings.append(
                ir.ConversionWarning(
                    ir.IMAGE_FORMAT_FALLBACK,
                    "An embedded image could not be decoded; skipped.",
                    page_number=number,
                )
            )
            continue
        asset = ir.Asset(
            id=f"img_{len(assets) + 1:03d}", format="png", data=buf.getvalue(), page_number=number
        )
        assets.append(asset)
        placed.append(
            _Placed(
                top=y_top,
                x0=left,
                x1=right,
                block=ir.Image(
                    meta=ir.BlockMeta(source="native", page_number=number), asset_id=asset.id
                ),
            )
        )
    return sorted(placed, key=lambda p: p.top)


@dataclass
class _ListItemSpec:
    lines: list[layout.Line]
    marker: layout.Marker
    x0: float


def _build_list_run(
    run: list[_ListItemSpec], page_number: int, footnote_ids: dict[str, str]
) -> list[ir.Block]:
    """Consecutive marker groups -> (possibly nested) lists by indent. Letter/roman markers
    that do not form a sequence (a single "M. Dupont …") stay paragraphs."""
    if not layout.is_marker_sequence([spec.marker for spec in run]):
        alpha = [s for s in run if s.marker.kind in ("letter", "roman")]
        if alpha and len(alpha) == len(run):
            return [layout.make_paragraph(s.lines, page_number, footnote_ids) for s in run]
        # mixed run: keep the real list items, turn lone letter/roman candidates into text
        out: list[ir.Block] = []
        pending: list[_ListItemSpec] = []
        for spec in run:
            if spec.marker.kind in ("letter", "roman"):
                if pending:
                    out.extend(_build_list_run(pending, page_number, footnote_ids))
                    pending = []
                out.append(layout.make_paragraph(spec.lines, page_number, footnote_ids))
            else:
                pending.append(spec)
        if pending:
            out.extend(_build_list_run(pending, page_number, footnote_ids))
        return out
    values = layout.sequence_values([spec.marker for spec in run]) or [s.marker.value for s in run]
    depths = layout.indent_depths([spec.x0 for spec in run])
    roots: list[ir.Block] = []
    stack: list[tuple[int, ir.ListBlock]] = []
    meta = ir.BlockMeta(source="native", page_number=page_number)
    for spec, value in zip(run, values, strict=True):
        depth = depths[spec.x0]
        runs = layout.strip_marker(layout.join_runs(spec.lines), spec.marker)
        item = ir.ListItem(
            blocks=[ir.Paragraph(meta=meta, inlines=layout.runs_to_inlines(runs, footnote_ids))]
        )
        while stack and stack[-1][0] > depth:
            stack.pop()
        if stack and stack[-1][0] == depth and stack[-1][1].ordered == spec.marker.ordered:
            stack[-1][1].items.append(item)
            continue
        if stack and stack[-1][0] == depth:
            stack.pop()  # ordered/unordered switch at the same depth: a new list
        new_list = ir.ListBlock(meta=meta, ordered=spec.marker.ordered, start=value, items=[item])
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


def _heading(
    lines: list[layout.Line], page_number: int, footnote_ids: dict[str, str]
) -> ir.Heading:
    runs = [
        layout.Run(r.text, italic=r.italic, sup=r.sup, href=r.href) for r in layout.join_runs(lines)
    ]
    return ir.Heading(
        meta=ir.BlockMeta(source="native", page_number=page_number),
        level=2,  # placeholder; assign_heading_levels ranks document-wide
        inlines=layout.runs_to_inlines(runs, footnote_ids),
        size_hint=lines[0].size,
    )


def _flow_blocks(
    flow: layout.Flow,
    objects: list[_Placed],
    page_number: int,
    body_mode: float,
    footnote_ids: dict[str, str],
) -> list[ir.Block]:
    """One flow -> blocks: headings, lists, paragraphs, and its tables/images by position."""
    items: list[tuple[float, int, ir.Block | list[_ListItemSpec]]] = []
    pending: list[_ListItemSpec] = []
    pending_top = 0.0
    seq = 0

    def add(top: float, payload: ir.Block | list[_ListItemSpec]) -> None:
        nonlocal seq
        items.append((top, seq, payload))
        seq += 1

    def flush() -> None:
        nonlocal pending
        if pending:
            add(pending_top, pending)
            pending = []

    for group in layout.group_paragraphs(flow.lines, body_mode):
        first = group[0]
        # heading signal wins over list markers: "1. Résumé" in 16pt bold is a heading
        if layout.is_heading(first, body_mode):
            flush()
            add(first.top, _heading(group, page_number, footnote_ids))
            continue
        marker = layout.list_marker(first.text)
        if marker is not None:
            if not pending:
                pending_top = first.top
            pending.append(_ListItemSpec(group, marker, first.x0))
            continue
        flush()
        add(first.top, layout.make_paragraph(group, page_number, footnote_ids))
    flush()
    for obj in objects:
        add(obj.top, obj.block)
    blocks: list[ir.Block] = []
    for _, _, payload in sorted(items, key=lambda item: (item[0], item[1])):
        if isinstance(payload, list):
            blocks.extend(_build_list_run(payload, page_number, footnote_ids))
        else:
            blocks.append(payload)
    return blocks


def _assign_objects(page: _NativePage) -> tuple[dict[int, list[_Placed]], list[_Placed]]:
    """Tables/images -> the flow they sit in (column by x, region by y). Objects outside
    every flow's vertical span are returned separately, placed between flows by y."""
    assigned: dict[int, list[_Placed]] = {i: [] for i in range(len(page.flows))}
    loose: list[_Placed] = []
    for obj in page.objects:
        if page.gutter is None or obj.x0 < page.gutter < obj.x1:
            kind = "full"
        else:
            kind = "left" if (obj.x0 + obj.x1) / 2 < page.gutter else "right"
        target = None
        for index, flow in enumerate(page.flows):
            top = min(ln.top for ln in flow.lines)
            bottom = max(ln.bottom for ln in flow.lines)
            if flow.kind == kind and top - 5 <= obj.top <= bottom + 5:
                target = index
                break
        if target is None:
            loose.append(obj)
        else:
            assigned[target].append(obj)
    return assigned, loose


def extract_pdf(
    data: bytes,
    *,
    filename: str | None = None,
    options: PdfOptions | None = None,
    deadline: float | None = None,
) -> PdfResult:
    """`deadline`: a time.monotonic() value; checked between pages (threads cannot be
    killed, so the native path stops cooperatively — ARCHITECTURE §6.2)."""
    opts = options if options is not None else PdfOptions()
    classification: PdfClassification = classify_pdf(data, opts)
    warnings: list[ir.ConversionWarning] = []
    pages_info: list[ir.PageInfo] = []
    assets: list[ir.Asset] = []
    native: list[_NativePage] = []

    native_numbers = [p.page_number for p in classification.pages if p.method == "text"]
    if native_numbers:
        pdf_images = open_pdf(data)
        try:
            with pdfplumber.open(io.BytesIO(data)) as pdf:
                for number in native_numbers:
                    _check_deadline(deadline)
                    pdf_page = pdf.pages[number - 1]
                    width, height = float(pdf_page.width), float(pdf_page.height)
                    chars = pdf_page.chars
                    # glyphs pdfminer mis-decodes (built-in font encoding) rewritten from pdfium's reading
                    text_repair.repair_chars(
                        chars,
                        text_repair.pdfium_reference(pdf_images[number - 1].get_textpage(), height),
                    )
                    printable = [c for c in chars if str(c["text"]).strip()]
                    # glyphs without a Unicode mapping ("(cid:N)"): rendered as U+FFFD (or
                    # read as a bullet at a line start), always reported
                    cid = sum(1 for c in printable if str(c["text"]).startswith("(cid:"))
                    if cid:
                        hint = (
                            "; try pdf_mode=ocr"
                            if cid / len(printable) > opts.garbage_ratio
                            else ""
                        )
                        warnings.append(
                            ir.ConversionWarning(
                                ir.TEXT_LAYER_GARBLED,
                                f"Text layer contains {cid} unmapped glyph(s){hint}.",
                                page_number=number,
                            )
                        )
                    words = pdf_page.extract_words()
                    found = tables.find_tables(pdf_page, words)
                    text_chars = [
                        c
                        for c in chars
                        if not any(
                            tables.inside_bbox(c["top"], c["bottom"], c["x0"], c["x1"], t.bbox)
                            for t in found
                        )
                    ]
                    links = [
                        (
                            str(h["uri"]),
                            (float(h["x0"]), float(h["top"]), float(h["x1"]), float(h["bottom"])),
                        )
                        for h in pdf_page.hyperlinks
                        if h.get("uri")
                    ]
                    flows, gutter, ambiguous = layout.build_flows(text_chars, width, links)
                    if ambiguous:
                        warnings.append(
                            ir.ConversionWarning(
                                ir.LAYOUT_AMBIGUOUS,
                                "Mixed column layout; read region by region (best effort).",
                                page_number=number,
                            )
                        )
                    objects = [
                        _Placed(t.bbox[1], t.bbox[0], t.bbox[2], tables.to_ir(t, number))
                        for t in found
                    ]
                    objects += _page_images(pdf_images, number, height, found, assets, warnings)
                    native.append(_NativePage(number, height, width, flows, gutter, objects))
                    pdf_page.close()  # drop pdfplumber's per-page caches: memory stays flat
        finally:
            pdf_images.close()

    headers, footers = _detect_headers_footers(native)
    page_numbers_removed = False
    for page in native:
        page_numbers_removed |= _remove_band_lines(page, headers, footers)
    if page_numbers_removed and not footers:
        footers = {"#": "Page numbers"}  # report the removal (HEADER_FOOTER_REMOVED)
    body_mode = layout.body_size_mode([ln for p in native for f in p.flows for ln in f.lines])

    blocks: list[ir.Block] = []
    footnotes: list[ir.Footnote] = []
    next_note = 1
    by_number = {page.number: page for page in native}
    for decision in classification.pages:
        number = decision.page_number
        if decision.method == "ocr":
            width_px, height_px = raster_dimensions(decision.width_pt, decision.height_pt, opts)
            pages_info.append(
                ir.PageInfo(page_number=number, method="ocr", width=width_px, height=height_px)
            )
            continue
        if opts.pdf_mode == "text" and decision.auto_method == "ocr":
            warnings.append(
                ir.ConversionWarning(
                    ir.TEXT_LAYER_GARBLED,
                    "Forced text mode on a page with little or garbled text.",
                    page_number=number,
                )
            )
        pages_info.append(
            ir.PageInfo(
                page_number=number,
                method="text",
                width=round(decision.width_pt),
                height=round(decision.height_pt),
            )
        )
        page = by_number[number]
        note_ids, notes, next_note = _extract_footnotes(page, body_mode, next_note)
        footnotes.extend(notes)
        assigned, loose = _assign_objects(page)
        flow_items: list[tuple[float, int, list[ir.Block]]] = []
        for index, flow in enumerate(page.flows):
            flow_items.append(
                (flow.top, index, _flow_blocks(flow, assigned[index], number, body_mode, note_ids))
            )
        for offset, obj in enumerate(loose):
            flow_items.append((obj.top, len(page.flows) + offset, [obj.block]))
        # Flows are already in reading order (columns left then right); loose objects go
        # before the first flow that starts below them.
        ordered: list[list[ir.Block]] = []
        flows_in_order = [item for item in flow_items if item[1] < len(page.flows)]
        loose_items = sorted(
            (item for item in flow_items if item[1] >= len(page.flows)), key=lambda i: i[0]
        )
        for top, _, flow_blocks in flows_in_order:
            while loose_items and loose_items[0][0] < top:
                ordered.append(loose_items.pop(0)[2])
            ordered.append(flow_blocks)
        ordered.extend(item[2] for item in loose_items)
        for part in ordered:
            blocks.extend(part)

    if headers or footers:
        meta = ir.BlockMeta(source="native")
        if headers:
            blocks.append(
                ir.Header(
                    meta=meta,
                    blocks=[
                        ir.Paragraph(meta=meta, inlines=[ir.Text(text=t)])
                        for _, t in sorted(headers.items())
                    ],
                )
            )
        if footers:
            blocks.append(
                ir.Footer(
                    meta=meta,
                    blocks=[
                        ir.Paragraph(meta=meta, inlines=[ir.Text(text=t)])
                        for _, t in sorted(footers.items())
                    ],
                )
            )
    blocks.extend(footnotes)

    document = ir.Document(
        blocks=blocks,
        pages=pages_info,
        metadata=ir.DocMetadata(
            format="pdf",
            filename=filename,
            page_count=classification.page_count,
            title=classification.title,
        ),
        warnings=warnings,
        assets=assets,
    )
    assign_heading_levels(document)
    return PdfResult(document=document, ocr_pages=classification.ocr_page_numbers)
