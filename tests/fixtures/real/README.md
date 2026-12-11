# Real-software samples

Documents saved by real office software, used by `tests/golden/test_real_samples.py`. Hand-built
fixtures (`tests/fixtures/docx_builders.py`) miss constructs real writers emit; these catch them.

| File | Produced by | Covers |
|---|---|---|
| `word_par-hlink-frags.docx` | Microsoft Office Word 16 | hyperlinks with a separate `w:anchor` fragment, bookmark-only links, a relative file link (refused) |
| `word_tbl-props.docx` | Microsoft Macintosh Word 14 (hand-annotated) | XML comments inside `document.xml`, rows with `w:gridBefore` / `w:gridAfter` |
| `word_having-images.docx` | Microsoft Macintosh Word 14 | body images and an image in the header (relationships of the header part) |
| `word_comments-rich-para.docx` | Microsoft Office Word 16 | comments (ignored with a warning) |
| `rapport_pdf_libreoffice.pdf` | LibreOffice 25.2.3.2 PDF export of `rapport_pdf_libreoffice.fodt` | 2 pages: bold numbered headings, inline bold/italic, link annotation, superscript footnote + note, spaced nested bullets, numbered list, bordered table with shaded header row and a merged cell, embedded image, repeated header and "Page N" footers, a paragraph running across the page break |
| `colonnes_libreoffice.pdf` | LibreOffice 25.2.3.2 PDF export of `colonnes_libreoffice.fodt` | two-line full-width title, italic abstract, two-column section, full-width conclusion, standalone page number on a single page |
| `rapport_libreoffice.docx` | LibreOffice 25.2.3.2, "MS Word 2007 XML" export of `rapport_libreoffice.fodt` | numbering carried by Heading styles, `mc:AlternateContent` text box (wps + VML fallback), `w:tblHeader` row with formatted cells, hyperlink character style (underline), nested bullets, numbered list, footnote, page break stored at the end of the previous paragraph |

**Licenses:**
- `rapport_libreoffice.*`, `rapport_pdf_libreoffice.*`, `colonnes_libreoffice.*`: authored for
  this project; the text and figures are fictitious. Dedicated to the public domain (CC0 1.0).
- `word_*.docx`: test documents of python-docx 1.2.0 (sdist, `features/steps/test_files/` and
  `tests/test_files/`), saved by Microsoft Word as recorded in their `docProps/app.xml`.
  MIT License, Copyright (c) 2013 Steve Canny: see `LICENSE-python-docx.txt` (must stay with
  the files). Renamed with a `word_` prefix, otherwise unmodified.

Regenerate a `.docx` after editing its `.fodt` source (then review the golden diff):

```bash
cd tests/fixtures/real
soffice --headless --convert-to 'docx:MS Word 2007 XML' rapport_libreoffice.fodt
soffice --headless --convert-to pdf rapport_pdf_libreoffice.fodt colonnes_libreoffice.fodt
cd ../../.. && .venv/bin/pytest tests/golden --update-goldens && git diff tests/golden/expected
```

LibreOffice is only a fixture-authoring tool here, never a runtime or test dependency: the
committed `.docx` is what the tests read. Word-specific constructs not present in these samples
(`w:smartTag`, `w:tblLook w:val`, `w:customXml`) are covered by
`tests/integration/test_docx_regressions.py` with hand-written XML in the shape Word emits.
All 47 python-docx test documents convert without error (checked when these were added).
