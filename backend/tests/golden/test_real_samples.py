"""Golden tests on documents saved by real office software (PROMPT §10: tests/fixtures/real/).

The synthetic fixtures (tests/fixtures/docx_builders.py) build OOXML by hand and miss what
real writers emit: mc:AlternateContent text boxes, numbering carried by Heading styles,
w:tblHeader rows, hyperlink character styles, page breaks stored at the end of the previous
paragraph. Each *.docx here has a golden real_<stem>.md; regenerate with --update-goldens.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.documents import ir
from app.documents.docx.extractor import extract_docx
from app.documents.markdown.renderer import render
from app.documents.pdf.text_extractor import extract_pdf
from tests.golden.goldens import check_golden

REAL = Path(__file__).resolve().parents[1] / "fixtures" / "real"
EXPECTED = Path(__file__).parent / "expected"
SAMPLES = sorted(REAL.glob("*.docx"))
PDF_SAMPLES = sorted(REAL.glob("*.pdf"))


@pytest.mark.parametrize("sample", SAMPLES, ids=[s.stem for s in SAMPLES])
def test_real_docx_golden(sample: Path, update_goldens: bool) -> None:
    doc = extract_docx(sample.read_bytes(), filename=sample.name)
    result = render(doc)
    check_golden(
        EXPECTED / f"real_{sample.stem}",
        result.markdown,
        doc.warnings + result.warnings,
        update_goldens,
    )


def test_libreoffice_sample_constructs() -> None:
    """What this sample exists to cover, asserted directly (not only through the golden)."""
    data = (REAL / "rapport_libreoffice.docx").read_bytes()
    doc = extract_docx(data)
    markdown = render(doc).markdown
    assert "# 1. Introduction" in markdown and "## 1.1 Contexte" in markdown  # style numbering
    assert "1. #" not in markdown
    assert "Encadré : objectif 2027 atteint à 80 %." in markdown  # mc:AlternateContent box
    assert markdown.count("Encadré : objectif") == 1  # Choice only, not Fallback too
    assert "[le rapport complet](https://example.com/rapport)" in markdown  # no <u> in link
    assert "| Europe | 1 240 | **1 510** |" in markdown  # formatted cell, escaped once
    assert "\\*\\*" not in markdown
    assert "1. Développer le réseau de partenaires.\n2. Lancer" in markdown  # tight list
    assert "\n---\n" not in markdown.replace("| --- |", "")  # page break renders nothing
    assert ir.TEXTBOX_FLATTENED in [w.code for w in doc.warnings]


def _word(name: str) -> tuple[ir.Document, str, list[str]]:
    doc = extract_docx((REAL / f"word_{name}.docx").read_bytes())
    result = render(doc)
    return doc, result.markdown, [w.code for w in doc.warnings + result.warnings]


def test_word_hyperlink_anchors_and_bookmarks() -> None:
    _, markdown, warnings = _word("par-hlink-frags")
    assert "(http://foo.com/#intro)" in markdown  # w:anchor appended as the fragment
    assert "(https://foo.com?q=bar#baz)" in markdown  # fragment already in the target
    assert "Two with link to bookmark." in markdown  # internal link: plain text, no <u>
    assert "<u>" not in markdown
    assert "Eight with link to file." in markdown  # relative file link refused
    assert ir.LINK_SCHEME_REMOVED in warnings


def test_word_xml_comments_and_grid_before_after() -> None:
    _, markdown, _ = _word("tbl-props")  # document.xml contains XML comments: no crash
    assert '<tr><td colspan="2"></td><td>h</td><td>i</td></tr>' in markdown  # gridBefore=2
    assert '<tr><td>h</td><td>i</td><td colspan="2"></td></tr>' in markdown  # gridAfter=2


def test_word_header_image_extracted_but_not_shipped_by_default() -> None:
    doc, _, warnings = _word("having-images")
    result = render(doc)
    header_ids = {
        b.asset_id
        for block in doc.blocks
        if isinstance(block, ir.Header)
        for b in block.blocks
        if isinstance(b, ir.Image)
    }
    assert header_ids  # the header's own relationships resolve (header part, not document)
    assert not header_ids & set(result.asset_ids)
    assert set(result.asset_ids) | header_ids == {a.id for a in doc.assets}
    assert ir.HEADER_FOOTER_REMOVED in warnings


def test_word_comments_ignored_with_warning() -> None:
    _, markdown, warnings = _word("comments-rich-para")
    assert "Some text worthy of note." in markdown
    assert ir.COMMENTS_IGNORED in warnings


@pytest.mark.parametrize("sample", PDF_SAMPLES, ids=[s.stem for s in PDF_SAMPLES])
def test_real_pdf_golden(sample: Path, update_goldens: bool) -> None:
    doc = extract_pdf(sample.read_bytes(), filename=sample.name).document
    result = render(doc)
    check_golden(
        EXPECTED / f"real_{sample.stem}",
        result.markdown,
        doc.warnings + result.warnings,
        update_goldens,
    )


def _pdf(name: str) -> tuple[ir.Document, str, list[str]]:
    doc = extract_pdf((REAL / f"{name}.pdf").read_bytes()).document
    result = render(doc)
    return doc, result.markdown, [w.code for w in doc.warnings + result.warnings]


def test_libreoffice_pdf_report_structure() -> None:
    """The review's failures, on a real producer's PDF (LibreOffice export)."""
    doc, md, warnings = _pdf("rapport_pdf_libreoffice")
    assert "# Rapport annuel 2026" in md
    assert "## 1. Introduction" in md and "### 1.1 Contexte" in md  # bold numbered headings
    assert "**12,4 %**" in md and "_nettement_" in md  # inline bold / italic
    assert "[le rapport complet](https://example.com/rapport)" in md  # link annotation
    assert "en 2026[^1]," in md and "[^1]: Chiffres provisoires, non audités." in md  # footnote
    assert "20261" not in md  # the mark never merges into the number
    assert "M. Dupont a signé" in md and "1. Dupont" not in md  # not a list
    assert "- Marché européen en croissance\n  - Allemagne\n  - Espagne\n" in md
    assert '<td colspan="2">Total des deux régions</td>' in md  # merged cell span
    assert "<th>Région</th>" in md  # shaded/bold header row
    assert "![](asset:img_001)" in md and len(doc.assets) == 1  # native-page image
    assert md.index("![](asset:img_001)") < md.index("Figure 1")
    assert "qualité du service après-vente." in md  # paragraph joined across the page break
    assert "Page 1" not in md and "Page 2" not in md and "Rapport annuel 2026\n\n" not in md[20:]
    assert ir.HEADER_FOOTER_REMOVED in warnings
    assert "1. Développer le réseau de partenaires.\n2. Lancer" in md


def test_libreoffice_pdf_two_columns() -> None:
    _, md, _ = _pdf("colonnes_libreoffice")
    order = [
        "# Analyse comparative des méthodes de conversion documentaire",  # 2-line title: one heading
        "_Résumé",
        "## 1. Méthode",
        "## 2. Résultats",
        "## 3. Conclusion",
        "couche texte fiable.",
    ]
    positions = [md.index(part) for part in order]
    assert positions == sorted(positions)
    assert "déjà une couche texte fiable." in md  # full-width paragraph not split by the gutter
    assert "Page 1" not in md  # standalone page number on a single page
