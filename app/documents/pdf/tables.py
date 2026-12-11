"""PDF table detection via pdfplumber: lines strategy first, text fallback.

Confidence check: >= 2 rows x 2 cols and cell-fill ratio >= 0.5 (ARCHITECTURE §5.2).
`is_header` only from real signals (ARCHITECTURE §4 Tables): first row where every
non-empty cell's chars are bold, or a fill rect differs from the body rows, and at
least one later row is not header-like. Never invented.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import pdfplumber.page

from app.documents import ir

_LINES_SETTINGS = {"vertical_strategy": "lines", "horizontal_strategy": "lines"}
_TEXT_SETTINGS = {"vertical_strategy": "text", "horizontal_strategy": "text"}
_MIN_ROWS = 2
_MIN_COLS = 2
_MIN_FILL = 0.5
_BOLD_FONT = re.compile(r"bold|black|heavy", re.IGNORECASE)

BBox = tuple[float, float, float, float]  # x0, top, x1, bottom


@dataclass
class FoundCell:
    text: str
    colspan: int = 1
    rowspan: int = 1


@dataclass
class FoundTable:
    bbox: BBox
    rows: list[list[str]]  # text grid, merged slots empty (kept for confidence checks)
    is_header: bool = False
    # cells per row with spans, covered slots omitted (from pdfplumber's cell geometry)
    cells: list[list[FoundCell]] | None = None


def _acceptable(rows: list[list[str | None]]) -> bool:
    if len(rows) < _MIN_ROWS:
        return False
    width = max(len(r) for r in rows)
    if width < _MIN_COLS:
        return False
    total = len(rows) * width
    filled = sum(1 for row in rows for cell in row if cell is not None and cell.strip())
    return filled / total >= _MIN_FILL


def _normalize(rows: list[list[str | None]]) -> list[list[str]]:
    width = max(len(r) for r in rows)
    return [[(cell or "").strip() for cell in row] + [""] * (width - len(row)) for row in rows]


def _chars_in(bbox: BBox, chars: list[dict]) -> list[dict]:  # type: ignore[type-arg]
    x0, top, x1, bottom = bbox
    return [
        ch
        for ch in chars
        if x0 <= (ch["x0"] + ch["x1"]) / 2 <= x1 and top <= (ch["top"] + ch["bottom"]) / 2 <= bottom
    ]


def _row_bold(row_cells: list[BBox | None], chars: list[dict]) -> bool:  # type: ignore[type-arg]
    saw_text = False
    for cell in row_cells:
        if cell is None:
            continue
        text_chars = [ch for ch in _chars_in(cell, chars) if ch["text"].strip()]
        if not text_chars:
            continue
        saw_text = True
        if not all(_BOLD_FONT.search(str(ch.get("fontname", ""))) for ch in text_chars):
            return False
    return saw_text


def _row_fill_colors(row_cells: list[BBox | None], rects: list[dict]) -> set[object]:  # type: ignore[type-arg]
    colors: set[object] = set()
    for cell in row_cells:
        if cell is None:
            continue
        cx0, ctop, cx1, cbottom = cell
        cell_area = max(1.0, (cx1 - cx0) * (cbottom - ctop))
        for rect in rects:
            if not rect.get("fill"):
                continue
            ix0, itop = max(cx0, rect["x0"]), max(ctop, rect["top"])
            ix1, ibottom = min(cx1, rect["x1"]), min(cbottom, rect["bottom"])
            if ix1 <= ix0 or ibottom <= itop:
                continue
            if (ix1 - ix0) * (ibottom - itop) / cell_area >= 0.5:
                color = rect.get("non_stroking_color")
                if color is not None and color not in (1, (1, 1, 1), [1, 1, 1]):
                    colors.add(tuple(color) if isinstance(color, (list, tuple)) else color)
    return colors


def _header_signal(table: object, page: pdfplumber.page.Page) -> bool:
    rows = getattr(table, "rows", None)
    if not rows or len(rows) < 2:
        return False
    chars = page.chars
    rects = page.rects
    row_cells = [[cell for cell in row.cells] for row in rows]
    first_bold = _row_bold(row_cells[0], chars)
    later_not_bold = any(not _row_bold(cells, chars) for cells in row_cells[1:])
    if first_bold and later_not_bold:
        return True
    first_colors = _row_fill_colors(row_cells[0], rects)
    if not first_colors:
        return False
    body_colors: set[object] = set()
    for cells in row_cells[1:]:
        body_colors |= _row_fill_colors(cells, rects)
    return bool(first_colors - body_colors)


def _span_cells(table: object, texts: list[list[str | None]]) -> list[list[FoundCell]]:
    """Cells with colspan/rowspan from pdfplumber's cell bboxes. A merged cell appears
    once (pdfplumber gives None for the slots it covers); its span is the number of grid
    column / row boundaries inside its bbox."""
    rows = getattr(table, "rows", [])
    boxes = [cell for row in rows for cell in row.cells if cell is not None]
    if not boxes:
        return [[FoundCell(t or "") for t in row] for row in texts]
    col_starts = sorted({round(b[0], 1) for b in boxes})
    row_starts = sorted({round(b[1], 1) for b in boxes})
    out: list[list[FoundCell]] = []
    for row, row_texts in zip(rows, texts, strict=False):
        cells: list[FoundCell] = []
        for bbox, text in zip(row.cells, row_texts, strict=False):
            if bbox is None:
                continue
            x0, top, x1, bottom = bbox
            colspan = sum(1 for c in col_starts if x0 - 1 <= c < x1 - 1)
            rowspan = sum(1 for r in row_starts if top - 1 <= r < bottom - 1)
            cells.append(FoundCell(_join_cell_lines(text or ""), max(1, colspan), max(1, rowspan)))
        out.append(cells)
    return out


def _join_cell_lines(text: str) -> str:
    """Wrapped lines inside a cell are one text: joined with spaces, de-hyphenated."""
    parts = [p.strip() for p in text.split("\n") if p.strip()]
    if not parts:
        return ""
    joined = parts[0]
    for part in parts[1:]:
        if joined[-1:] in "-\u00ad\u2010" and part[:1].islower():
            joined = joined[:-1] + part
        else:
            joined += " " + part
    return joined


def _text_table_reliable(table: object, page: pdfplumber.page.Page, words: list[dict]) -> bool:  # type: ignore[type-arg]
    """Text-strategy confidence: no word cuts (incl. outer edges) and every row's cells
    account for ALL page words in the row band (rejects partial slices of prose)."""
    bbox = table.bbox  # type: ignore[attr-defined]
    x0, top, x1, bottom = bbox
    boundaries: set[float] = {x0, x1}
    for row in getattr(table, "rows", []):
        for cell in row.cells:
            if cell is not None:
                boundaries.add(cell[0])
                boundaries.add(cell[2])
    for word in words:
        if word["bottom"] < top or word["top"] > bottom:
            continue
        if any(word["x0"] < b < word["x1"] for b in boundaries):
            return False
    rows = table.extract()  # type: ignore[attr-defined]
    for row, cells in zip(getattr(table, "rows", []), rows, strict=True):
        cell_bboxes = [c for c in row.cells if c is not None]
        if not cell_bboxes:
            continue
        row_top = min(c[1] for c in cell_bboxes)
        row_bottom = max(c[3] for c in cell_bboxes)
        band_words = [
            w["text"]
            for w in words
            if row_top - 1 <= (w["top"] + w["bottom"]) / 2 <= row_bottom + 1
        ]
        cell_words = " ".join(c or "" for c in cells).split()
        if sorted(band_words) != sorted(cell_words):
            return False
    return True


def find_tables(page: pdfplumber.page.Page, words: list[dict] | None = None) -> list[FoundTable]:  # type: ignore[type-arg]
    found: list[FoundTable] = []
    page_words = words if words is not None else page.extract_words()
    for settings in (_LINES_SETTINGS, _TEXT_SETTINGS):
        is_text_strategy = settings is _TEXT_SETTINGS
        for table in page.find_tables(table_settings=settings):
            rows = table.extract()
            if not _acceptable(rows):
                continue
            if is_text_strategy and not _text_table_reliable(table, page, page_words):
                continue
            found.append(
                FoundTable(
                    bbox=table.bbox,
                    rows=_normalize(rows),
                    is_header=_header_signal(table, page),
                    cells=_span_cells(table, rows),
                )
            )
        if found:
            break  # lines strategy succeeded; no text fallback needed
    return found


def to_ir(table: FoundTable, page_number: int) -> ir.Table:
    meta = ir.BlockMeta(source="native", page_number=page_number)
    grid = (
        table.cells
        if table.cells is not None
        else [[FoundCell(t) for t in row] for row in table.rows]
    )
    rows: list[list[ir.Cell]] = []
    for row_index, row in enumerate(grid):
        cells: list[ir.Cell] = []
        for cell in row:
            text = _join_cell_lines(cell.text)
            blocks: list[ir.Block] = (
                [ir.Paragraph(meta=meta, inlines=[ir.Text(text=text)])] if text else []
            )
            cells.append(
                ir.Cell(
                    blocks=blocks,
                    colspan=cell.colspan,
                    rowspan=cell.rowspan,
                    is_header=table.is_header and row_index == 0,
                )
            )
        rows.append(cells)
    return ir.Table(meta=meta, rows=rows)


def inside_bbox(
    line_top: float,
    line_bottom: float,
    x0: float,
    x1: float,
    bbox: BBox,
    tolerance: float = 2.0,
) -> bool:
    bx0, btop, bx1, bbottom = bbox
    center_y = (line_top + line_bottom) / 2
    center_x = (x0 + x1) / 2
    return (
        btop - tolerance <= center_y <= bbottom + tolerance
        and bx0 - tolerance <= center_x <= bx1 + tolerance
    )
