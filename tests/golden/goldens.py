"""Golden-file helper: Markdown in `<stem>.md`, warning codes in `<stem>.warnings`.

Warnings are part of the contract (a lost TEXTBOX_FLATTENED or a new LINK_SCHEME_REMOVED is a
behaviour change), so they are compared too: one code per line, extractor warnings first, then
renderer warnings, in emission order. Regenerate on purpose with `pytest --update-goldens` and
review the diff.
"""

from __future__ import annotations

from pathlib import Path

from app.documents import ir


def check_golden(
    stem: Path, markdown: str, warnings: list[ir.ConversionWarning], update: bool
) -> None:
    md_path = stem.with_name(stem.name + ".md")
    warn_path = stem.with_name(stem.name + ".warnings")
    codes = "".join(f"{w.code}\n" for w in warnings)
    if update:
        md_path.parent.mkdir(parents=True, exist_ok=True)
        md_path.write_text(markdown, encoding="utf-8")
        warn_path.write_text(codes, encoding="utf-8")
    assert md_path.exists(), f"missing golden {md_path}; run: pytest --update-goldens"
    assert warn_path.exists(), f"missing golden {warn_path}; run: pytest --update-goldens"
    assert markdown == md_path.read_text(encoding="utf-8")
    assert codes == warn_path.read_text(encoding="utf-8")
