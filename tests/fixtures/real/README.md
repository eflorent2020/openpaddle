# Real-software samples

Documents saved by real office software, used by `tests/golden/test_real_samples.py`. Hand-built
fixtures (`tests/fixtures/docx_builders.py`) miss constructs real writers emit; these catch them.

| File | Produced by | Covers |
|---|---|---|
| `rapport_libreoffice.docx` | LibreOffice 25.2.3.2, "MS Word 2007 XML" export of `rapport_libreoffice.fodt` | numbering carried by Heading styles, `mc:AlternateContent` text box (wps + VML fallback), `w:tblHeader` row with formatted cells, hyperlink character style (underline), nested bullets, numbered list, footnote, page break stored at the end of the previous paragraph |

**License:** authored for this project; the text is fictitious. Dedicated to the public domain
(CC0 1.0). No third-party content.

Regenerate a `.docx` after editing its `.fodt` source (then review the golden diff):

```bash
cd tests/fixtures/real
soffice --headless --convert-to 'docx:MS Word 2007 XML' rapport_libreoffice.fodt
cd ../../.. && .venv/bin/pytest tests/golden --update-goldens && git diff tests/golden/expected
```

LibreOffice is only a fixture-authoring tool here, never a runtime or test dependency: the
committed `.docx` is what the tests read. Still wanted: a sample saved by Microsoft Word itself
(Word-specific output such as `w:smartTag`, `w:tblLook w:val`, `w:customXml` is covered by
`tests/integration/test_docx_regressions.py` with hand-written XML in the shape Word emits).
