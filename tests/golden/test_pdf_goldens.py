"""Golden Markdown tests for PDF native-path heuristics (PROMPT §10 Phase 4 gate)."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.documents.markdown.renderer import render
from app.documents.pdf.text_extractor import extract_pdf
from tests.fixtures.pdf_builders import NATIVE_BUILDERS
from tests.golden.goldens import check_golden

EXPECTED = Path(__file__).parent / "expected"


@pytest.mark.parametrize("name", sorted(NATIVE_BUILDERS))
def test_pdf_golden(name: str, update_goldens: bool) -> None:
    data = NATIVE_BUILDERS[name]()
    document = extract_pdf(data, filename=f"{name}.pdf").document
    result = render(document)
    check_golden(
        EXPECTED / f"pdf_{name}",
        result.markdown,
        document.warnings + result.warnings,
        update_goldens,
    )
