"""Document-wide heading level assignment (ARCHITECTURE §3, shared PDF + OCR paths).

Extractors set `Heading.size_hint` (PDF: font size; OCR: box height converted to points).
After page assembly, distinct size_hint values are clustered (values within 15% merged),
ranked descending, and mapped rank -> level 1..4. Deterministic, document-wide.
DOCX headings (size_hint None) keep their style/outline levels — never re-ranked.
A pinned title (size_hint None, level 1: OCR `doc_title`) keeps H1 and shifts the
size-ranked headings down one level, so a large section title cannot outrank it.
"""

from __future__ import annotations

from app.documents import ir

_MERGE_FACTOR = 0.85  # values within 15% of the cluster anchor merge
_MAX_LEVEL = 4


def _iter_headings(blocks: list[ir.Block]) -> list[ir.Heading]:
    found: list[ir.Heading] = []
    for block in blocks:
        if isinstance(block, ir.Heading):
            found.append(block)
        elif isinstance(block, ir.ListBlock):
            for item in block.items:
                found.extend(_iter_headings(item.blocks))
        elif isinstance(block, (ir.Quote, ir.Header, ir.Footer, ir.Footnote)):
            found.extend(_iter_headings(block.blocks))
    return found


def assign_heading_levels(document: ir.Document) -> None:
    headings = _iter_headings(document.blocks)
    hinted = [h for h in headings if h.size_hint is not None]
    if not hinted:
        return
    offset = 1 if any(h.size_hint is None and h.level == 1 for h in headings) else 0
    sizes = sorted({h.size_hint for h in hinted if h.size_hint is not None}, reverse=True)
    anchors: list[float] = []
    for size in sizes:
        if anchors and size >= _MERGE_FACTOR * anchors[-1]:
            continue
        anchors.append(size)
    for heading in hinted:
        assert heading.size_hint is not None
        for rank, anchor in enumerate(anchors, start=1):
            if heading.size_hint >= _MERGE_FACTOR * anchor:
                heading.level = min(_MAX_LEVEL, rank + offset)
                break
