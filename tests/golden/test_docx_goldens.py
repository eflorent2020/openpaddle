"""Golden Markdown tests: fixture DOCX -> expected.md (PROMPT §10).

Regenerate on purpose with `pytest --update-goldens` and review the diff.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.documents.docx.extractor import extract_docx
from app.documents.markdown.renderer import RenderOptions, render
from tests.fixtures.docx_builders import BUILDERS

EXPECTED = Path(__file__).parent / "expected"

# Non-default render options for specific fixtures.
OPTIONS: dict[str, RenderOptions] = {
    "headers_footers": RenderOptions(include_headers_footers=True),
}


@pytest.mark.parametrize("name", sorted(BUILDERS))
def test_docx_golden(name: str, update_goldens: bool) -> None:
    data = BUILDERS[name]()
    doc = extract_docx(data, filename=f"{name}.docx")
    markdown = render(doc, OPTIONS.get(name)).markdown
    path = EXPECTED / f"docx_{name}.md"
    if update_goldens:
        EXPECTED.mkdir(parents=True, exist_ok=True)
        path.write_text(markdown, encoding="utf-8")
    assert path.exists(), f"missing golden {path}; run: pytest --update-goldens"
    assert markdown == path.read_text(encoding="utf-8")
