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

REAL = Path(__file__).resolve().parents[1] / "fixtures" / "real"
EXPECTED = Path(__file__).parent / "expected"
SAMPLES = sorted(REAL.glob("*.docx"))


@pytest.mark.parametrize("sample", SAMPLES, ids=[s.stem for s in SAMPLES])
def test_real_docx_golden(sample: Path, update_goldens: bool) -> None:
    doc = extract_docx(sample.read_bytes(), filename=sample.name)
    markdown = render(doc).markdown
    path = EXPECTED / f"real_{sample.stem}.md"
    if update_goldens:
        path.write_text(markdown, encoding="utf-8")
    assert path.exists(), f"missing golden {path}; run: pytest --update-goldens"
    assert markdown == path.read_text(encoding="utf-8")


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
