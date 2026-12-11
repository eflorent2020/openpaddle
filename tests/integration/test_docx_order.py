"""Document-order preservation (PROMPT §3.1): paragraphs, tables, lists, images interleaved."""

from __future__ import annotations

import io

from docx import Document
from docx.enum.text import WD_BREAK

from app.documents.docx.extractor import extract_docx
from app.documents.markdown.renderer import render
from tests.fixtures.docx_builders import png_bytes


def test_mixed_document_order() -> None:
    d = Document()
    d.add_heading("Titre", level=1)
    d.add_paragraph("Premier paragraphe.")
    t = d.add_table(rows=1, cols=2)
    t.cell(0, 0).text = "x"
    t.cell(0, 1).text = "y"
    d.add_paragraph("Deuxième paragraphe.", style="List Bullet")
    d.add_picture(io.BytesIO(png_bytes((0, 255, 0))))
    p = d.add_paragraph("Troisième.")
    p.add_run().add_break(WD_BREAK.PAGE)
    d.add_paragraph("Quatrième.")
    buf = io.BytesIO()
    d.save(buf)

    doc = extract_docx(buf.getvalue(), filename="mix.docx")
    kinds = [type(b).__name__ for b in doc.blocks]
    assert kinds == [
        "Heading",
        "Paragraph",
        "Table",
        "ListBlock",
        "Image",
        "Paragraph",
        "PageBreak",
        "Paragraph",
    ]
    markdown = render(doc).markdown
    positions = [
        markdown.index(s)
        for s in (
            "# Titre",
            "Premier",
            "| x | y |",
            "- Deuxième",
            "asset:img_001",
            "Troisième",
            "Quatrième",
        )
    ]
    assert positions == sorted(positions)
    # The page break stays in the IR (above) but renders nothing (ARCHITECTURE §4).
    assert "---" not in markdown.replace("| --- | --- |", "")
