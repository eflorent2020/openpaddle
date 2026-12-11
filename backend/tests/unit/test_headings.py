from __future__ import annotations

from app.documents import ir
from app.documents.headings import assign_heading_levels


def heading(size: float | None, level: int = 2) -> ir.Heading:
    return ir.Heading(
        meta=ir.BlockMeta(source="native"),
        level=level,
        inlines=[ir.Text(text="H")],
        size_hint=size,
    )


def test_ranking_and_clustering() -> None:
    doc = ir.Document(
        blocks=[heading(24), heading(16), heading(13), heading(11.5)],
        metadata=ir.DocMetadata(format="pdf"),
    )
    assign_heading_levels(doc)
    levels = [b.level for b in doc.blocks if isinstance(b, ir.Heading)]
    assert levels == [1, 2, 3, 3]  # 11.5 within 15% of 13 -> same cluster


def test_max_four_levels() -> None:
    doc = ir.Document(
        blocks=[heading(s) for s in (30, 24, 20, 16, 13)],
        metadata=ir.DocMetadata(format="pdf"),
    )
    assign_heading_levels(doc)
    levels = [b.level for b in doc.blocks if isinstance(b, ir.Heading)]
    assert levels == [1, 2, 3, 4, 4]


def test_docx_headings_untouched() -> None:
    doc = ir.Document(
        blocks=[heading(None, level=5), heading(24)],
        metadata=ir.DocMetadata(format="docx"),
    )
    assign_heading_levels(doc)
    assert isinstance(doc.blocks[0], ir.Heading) and doc.blocks[0].level == 5
    assert isinstance(doc.blocks[1], ir.Heading) and doc.blocks[1].level == 1


def test_nested_headings_ranked() -> None:
    inner = heading(16)
    lst = ir.ListBlock(
        meta=ir.BlockMeta(source="native"),
        items=[ir.ListItem(blocks=[inner])],
    )
    doc = ir.Document(blocks=[heading(24), lst], metadata=ir.DocMetadata(format="pdf"))
    assign_heading_levels(doc)
    assert inner.level == 2


def test_no_hinted_headings_noop() -> None:
    doc = ir.Document(blocks=[heading(None, 3)], metadata=ir.DocMetadata(format="docx"))
    assign_heading_levels(doc)
    assert isinstance(doc.blocks[0], ir.Heading) and doc.blocks[0].level == 3
