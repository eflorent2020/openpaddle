# ARCHITECTURE — Document-to-Markdown API (v1)

> **Phase 1 design document.** Single source of truth for implementation: [PROMPT.md](../PROMPT.md)
> (locked decisions D1–D12); empirical engine facts: [paddle-notes.md](paddle-notes.md) (Phase 0).
> Where this document proposes a change to an *assumed default* or challenges the prompt, it is
> listed in §16 (Recommendations) and flagged in the Phase 1 report. **Locked decisions are not
> changed here.** Status: **approved 2026-12-10** (R6 = `fr`, R12, R21 explicitly approved).
> **Auth update:** the API-key design (PROMPT §4) was superseded by e-actes DPoP-bound ES256
> tokens (e-actes.app `DESIGN.md` §2); the auth sections below describe the current design.

---

## 1. Mission & scope

One synchronous REST endpoint converts **DOCX / PDF / images → GitHub-Flavored Markdown**.
Native extraction whenever text already exists; **PP-StructureV3** (PaddleOCR 3.8.0,
paddlepaddle **3.2.2 pinned** — see Phase 0 §8) only where pixels are the only source.
e-actes DPoP-token auth (offline ES256 verification), no document persistence, usage
metering in SQLite, CPU-first Docker with a GPU build target. Non-goals per PROMPT §1
(no async jobs, no frontend, no billing, …).

## 2. Components

```
HTTP (FastAPI, uvicorn --workers 1)
  api/routes/{me,convert,usage,meta}.py           thin routers, no business logic
  api/dependencies.py                             auth, request-id, options parsing
  api/errors.py                                   error envelope + exception handlers
  core/{config,dpop,exceptions,logging}.py        Settings, DPoP verification, error codes, JSON logs
  db/{base,session}.py  db/models/  db/repositories/
  schemas/                                        public Pydantic v2 models (boundary only)
  documents/
    ingest.py      multipart | base64 JSON → InputDocument(bytes, declared_name, size)
    detect.py      magic-byte sniffing → Format{docx,pdf,image}
    safety.py      streaming size, zip-bomb, image-bomb, encryption checks
    ir.py          Document IR (dataclasses, §3)
    docx/          extractor.py numbering.py styles.py        (native OOXML → IR)
    pdf/           classifier.py text_extractor.py layout.py tables.py rasterizer.py
    markdown/      renderer.py escape.py                      (IR → GFM, §4)
  engines/
    base.py        OcrEngine protocol (IR in/out, no paddle types)
    fake.py        canned IR for tests
    pool.py        OcrWorkerPool supervisor (§6)
    paddle/        adapter.py languages.py  ← ONLY place importing paddleocr/paddle
  services/
    conversion_service.py  orchestrator: plan(InputDocument, ConvertOptions) → ConversionPlan;
                           execute(ConversionPlan) → ConversionResult (no HTTP/DB knowledge)
    usage_service.py       short post-processing transaction
    rate_limit.py (interface + in-memory impl)
  cli.py           download-models / backup-db
```

**Request lifecycle (`POST /v1/convert`)** — no DB session open during extraction/inference:

1. Request-ID middleware assigns `X-Request-ID` (uuid4 hex) for every response.
2. Auth dependency: **offline** DPoP verification (§8; e-actes.app DESIGN.md §2) — token
   header/signature/claims + single-use proof → identity `sub` (user) / `sid` (device).
   **No DB access at all.**
3. Rate limiter check (per-account fixed window on `sub`, in memory) → 429 + `Retry-After`.
4. Ingest: stream body with **running size enforcement** (both transports) → `InputDocument`.
5. Detect format by magic bytes; safety checks (zip-bomb / image pixels / encryption).
6. **Plan** — `ConversionService.plan(InputDocument, ConvertOptions) -> ConversionPlan`
   (pure, synchronous, no DB, off the event loop under the native limiter): page count +
   encryption, page limits, PDF page classification (cheap pypdfium2 pass), DOCX native
   extraction to IR (needed for the word count; kept in the plan, not redone), count of
   OCR units (OCR pages / multi-page TIFF frames / DOCX embedded images when
   `ocr_embedded_images`). Returns `estimated_native_pages`, `estimated_ocr_pages`,
   `estimated_credits`.
7. **Quota pre-check** — the *route handler* (via `usage_service.credits_this_month(sub)`
   against the estimated credits, one short read transaction, closed before step 8) →
   `USAGE_LIMIT_EXCEEDED` 402. The service layer never sees the DB.
8. **Execute** — `ConversionService.execute(plan) -> ConversionResult` (pure, synchronous):
   native text pages via `PdfTextExtractor`; OCR units via `OcrWorkerPool` (rasterize one page
   at a time → PNG bytes → worker → IR); assemble IR in page order; `MarkdownRenderer.render`.
   `convert(doc, opts) = execute(plan(doc, opts))` is kept as a convenience for callers with no
   quota (tests, CLI, future async jobs).
9. `UsageService.record()` in a **new short transaction** (failed conversions: credits=0).
10. Response: JSON envelope, or raw markdown when `Accept: text/markdown` / `?format=md`
   (usage in headers). Errors: sanitized envelope (§9.4), never internals.

Principles (PROMPT §2): one IR + one renderer; paddle isolated behind the port; no DB transaction
during processing; `plan()`/`execute()` are pure/synchronous so async jobs can wrap them later
(the plan → quota → execute split is the only DB touch-point and lives in the router layer).

## 3. Document IR (full spec)

Internal **dataclasses** (frozen where practical), picklable for worker IPC, never exposed raw.
Pydantic is used only at the API boundary (`schemas/`). All text is Unicode **NFC-normalized at
render time**, not in the IR (extractors keep source text verbatim).

```python
Source = Literal["native", "ocr"]

# ---- Inlines ----
@dataclass
class Text:          # a run; adjacent runs with equal formatting merged by extractors
    text: str
    bold: bool = False
    italic: bool = False
    underline: bool = False
    strike: bool = False
    code: bool = False
@dataclass
class Link:
    href: str                 # resolved relationship target; external targets kept as strings
    children: list[Inline]
@dataclass
class LineBreak: ...
@dataclass
class FootnoteRef:
    id: str                   # matches Footnote.id
Inline = Text | Link | LineBreak | FootnoteRef

# ---- Blocks (every block carries BlockMeta) ----
@dataclass
class BlockMeta:
    source: Source
    page_number: int | None = None      # None for DOCX (no fixed pagination)
    confidence: float | None = None     # OCR only; aggregated REAL scores; never invented
@dataclass
class Heading:    meta: BlockMeta; level: int; inlines: list[Inline]        # level 1..6
                  size_hint: float | None = None   # estimated font size in points.
                                                   # PDF native: the font size.
                                                   # OCR: median text-box height px
                                                   #   / OCR_BOX_TO_FONT_RATIO (1.13, measured,
                                                   #   paddle-notes §5.1) × 72 / DPI (raster DPI
                                                   #   for PDF pages; image DPI metadata, else
                                                   #   200, for image inputs).
                                                   # Same unit for both sources, so hybrid PDFs
                                                   # rank together. None for DOCX.
@dataclass
class Paragraph:  meta: BlockMeta; inlines: list[Inline]
@dataclass
class ListItem:   blocks: list[Block]        # nesting = a ListBlock among the item's blocks;
                                             # depth is structural, never stored separately
@dataclass
class ListBlock:  meta: BlockMeta; ordered: bool; start: int; items: list[ListItem]
@dataclass
class Cell:       blocks: list[Block]; colspan: int = 1; rowspan: int = 1; is_header: bool = False
@dataclass
class Table:      meta: BlockMeta; rows: list[list[Cell]]
@dataclass
class Image:      meta: BlockMeta; asset_id: str; alt: str; ocr_text: str | None = None
@dataclass
class CodeBlock:  meta: BlockMeta; text: str; language: str | None = None
@dataclass
class Formula:    meta: BlockMeta; kind: Literal["latex", "text"]; content: str
                  # one field + discriminator: the "exactly one of latex/text" invariant
                  # is enforced by the type (empty content → the extractor emits nothing)
@dataclass
class Quote:      meta: BlockMeta; blocks: list[Block]
@dataclass
class PageBreak:  meta: BlockMeta
@dataclass
class Header:     meta: BlockMeta; blocks: list[Block]                     # kept apart from body flow
@dataclass
class Footer:     meta: BlockMeta; blocks: list[Block]
@dataclass
class Footnote:   meta: BlockMeta; id: str; blocks: list[Block]
Block = Heading | Paragraph | ListBlock | Table | Image | CodeBlock | Formula | Quote \
      | PageBreak | Header | Footer | Footnote

# ---- Document-level ----
@dataclass
class PageInfo:
    page_number: int
    method: Literal["text", "ocr"]        # per-page decision (PDF/image); DOCX → pages empty
    width: int; height: int               # PDF: points (text) / pixels (ocr); image: pixels
    mean_confidence: float | None = None  # OCR pages only; mean of real line scores
@dataclass
class ConversionWarning:   # not `Warning`: that shadows the Python builtin
    code: str; message: str; page_number: int | None = None
@dataclass
class DocMetadata:
    format: Literal["docx", "pdf", "image"]
    filename: str | None                  # declared name, sanitized; never a path
    page_count: int                       # DOCX: estimated words/DOCX_WORDS_PER_PAGE (ceil)
    language: str | None                  # effective OCR language if any OCR ran
    title: str | None = None              # only if present in source metadata; never invented
@dataclass
class Asset:
    id: str                               # "img_001"… stable document order
    format: str                           # sniffed real format: png|jpeg|…
    data: bytes                           # original bytes (DOCX) or region crop (OCR)
    page_number: int | None
@dataclass
class Document:
    blocks: list[Block]
    pages: list[PageInfo]
    metadata: DocMetadata
    warnings: list[ConversionWarning]
    assets: list[Asset]
```

Rules:
- `confidence`/`mean_confidence` come only from real engine scores (line scores inside a block
  bbox; table cell scores for tables). No scores → `None`. Never fabricated (PROMPT rule 6).
- Unknown/unsupported structures → plain `Paragraph` + `ConversionWarning` (codes in §9.5), never a failure.
- `Header`/`Footer`/`Footnote` blocks live at document level (appended after body blocks);
  the renderer decides placement (§4).
- Warning codes (initial set): `TEXTBOX_FLATTENED`, `EQUATION_FLATTENED`, `TRACKED_CHANGES_ACCEPTED`,
  `COMMENTS_IGNORED`, `SMARTART_IGNORED`, `CHART_IGNORED`, `OLE_IGNORED`, `LAYOUT_AMBIGUOUS`,
  `TABLE_FLATTENED`, `TABLE_HEADER_ASSUMED`, `OCR_LOW_CONFIDENCE`, `IMAGE_FORMAT_FALLBACK`,
  `UNSUPPORTED_REGION`, `ENDNOTES_APPENDED`, `HEADER_FOOTER_REMOVED`, `LINK_SCHEME_REMOVED`,
  `TEXT_LAYER_GARBLED`, `LEGACY_DOC_CONVERTED`, `ODT_CONVERTED`, `MACROS_REMOVED`.
- **Heading levels for PDF/OCR** (`documents/headings.py`, shared): extractors emit `Heading`
  with `size_hint`; after page assembly, `assign_heading_levels(document)` clusters distinct
  `size_hint` values (values within 15 % merged — wider than the ±11 % spread of the
  measured box-to-font ratio, so one OCR heading level does not split in two), ranks them
  descending and maps rank → level
  1..4 (an OCR `doc_title` is pinned to level 1 and ranked titles start at 2). Deterministic,
  document-wide (not per page). DOCX levels come from styles/outline and are not re-ranked.

## 4. Markdown rendering rules (single GFM renderer)

Deterministic: **same input + same options → byte-identical markdown**. No timestamps, no random
IDs in the body; assets numbered in document order; NFC normalization; whitespace runs collapsed
to single spaces (except code/pre); exactly one blank line between blocks; trailing newline.

- **Headings**: ATX `#`×level + space. Levels clamped 1–6.
- **Paragraphs**: inline rendering; hard `LineBreak` → two trailing spaces + `\n` (GFM hard break).
- **Emphasis**: bold `**`, italic `_`, strike `~~`; nested emphasis ordered outer→inner
  deterministically; `code` runs → backticks (delimiter chosen longest-free of content).
  **Underline**: dropped by default; `<u>…</u>` when `html_allowed=true`.
- **Links**: `[text](href)`; href percent-encoded where needed (spaces, `<`, `>`, unbalanced
  parentheses); empty text → href as text. Autolinks not synthesized.
  **Scheme allowlist** (hrefs come from untrusted documents): `http`, `https`, `mailto` and
  in-document fragments (`#…`) only. Scheme compared case-insensitively **after** stripping
  ASCII whitespace/control chars and HTML-entity decoding (defeats `java\tscript:` /
  `&#106;avascript:`). Anything else (`javascript:`, `data:`, `vbscript:`, `file:`, relative
  paths…) → link dropped, its text rendered as plain text, one `LINK_SCHEME_REMOVED` warning
  per document. Same rule for HTML `<a>` in HTML-table output.
- **Lists**: `- ` bullets; ordered `<start>. ` (correct start number, increments per item).
  Nesting indent = marker width of parent (2 for `- `, 3 for `1. `); continuation blocks indented
  to content column. Items containing multiple blocks separated by blank lines (loose list) only
  when needed; otherwise tight.
- **Tables**: GFM pipe table **iff** rectangular (all rows same effective column count), no
  merged cells (`colspan=rowspan=1`), cells contain inline-only content, **and the first row
  is a header row** (`is_header`). Escape `|` as `\|`; cell newlines → `<br>` if `html_allowed`
  else space. Otherwise: HTML `<table>` when `html_allowed=true` (default); else flattened pipe
  table (merged cells expanded, blocks joined with spaces) + `TABLE_FLATTENED` warning.
  No header row: HTML output; if `html_allowed=false`, first row used as header +
  `TABLE_HEADER_ASSUMED` warning (documented, deterministic — not silent).
  - **Where `is_header` comes from** (real signals only, rule 6):
    DOCX — `w:tblHeader` on the row, **or** `w:tblLook` `firstRow="1"` (or the legacy
    `w:val` bitmask `0x0020`) on the table — Word sets this by default on new tables, so most
    business DOCX tables qualify; PDF — first row where **every non-empty cell's chars are
    bold** (font name contains `Bold`/`Black`/`Heavy`, or a fill rect differs from the body
    rows) and at least one later row is not; OCR — `<th>` in the HTML (PP-StructureV3 never
    emits it, Phase 0 §5) → **no header**.
  - **Expected outcome (product decision — R12, approved 2026-12-10):** simple DOCX tables → pipe
    tables; PDF tables → pipe tables only when the header row is styled; **OCR tables → HTML
    `<table>`** (or flattened + `TABLE_HEADER_ASSUMED` when `html_allowed=false`). The
    alternative — always treating the first row as a header — would produce pipe tables
    everywhere but invents structure on header-less tables (rule 6).
- **Code**: fenced ``` with language when known; fence length > longest internal run.
- **Formula**: `kind="latex"` → `$$…$$` (display); `kind="text"` → plain paragraph.
  (GFM math is a de-facto extension; documented in README limitations.)
- **Quote**: `> ` prefix per line.
- **Images** (`options.images`): `none` → drop image, keep `ocr_text`;
  `reference` (default) → `![alt](asset:img_001)` and base64 in envelope `assets[]`;
  `embed` → `![alt](data:image/<fmt>;base64,…)`. Alt text escaped. **Recognized text is never
  dropped:** in every mode an image's `ocr_text` follows it, one recognized line per line (hard
  breaks; `<br>` inside HTML tables). Text in picture regions (ID cards, forms, stamps, a footer
  read as an image) is not prose, so it is never collapsed into one paragraph.
- **Page markers**: `<!-- page: N -->` before each page's first block when `page_markers=true`
  (driven by `meta.page_number`, not by `PageBreak` blocks). This is the **only** page
  separator in the output.
- **PageBreak**: **renders nothing** (no `---`). It only exists in the IR for DOCX explicit
  breaks (`w:br w:type="page"`, `pageBreakBefore`), so a future option can use it. PDF/OCR
  assembly does **not** insert `PageBreak` blocks between pages (pages are tracked by
  `page_number`). Rationale: a `---` per page clutters the text, splits paragraphs that run
  across pages, and a `---` right after a text line is a setext-heading trap.
- **Cross-page paragraph join** (PDF native pages only): if the last body block of page N and
  the first body block of page N+1 (after header/footer removal) are both `Paragraph`s, the
  former doesn't end with terminal punctuation (`.!?:;` or CJK equivalents) and the latter
  starts lowercase, they are merged (with de-hyphenation) — the same rule as line joining.
  Skipped when `page_markers=true` (the marker must sit between them) and never applied to OCR
  pages.
- **Headers/footers**: removed from body by default (+ no warning per page; one informational
  warning when removed). `include_headers_footers=true` → final sections
  `## Headers` / `## Footers` (document order, deduplicated identical runs).
- **Footnotes**: GFM `[^id]` refs inline; definitions `[^id]: …` appended at document end.
  Endnotes appended as regular paragraphs under `## Endnotes` + `ENDNOTES_APPENDED` warning.
- **Escaping** (`escape.py`) — **context-sensitive**, minimal, so ordinary prose stays
  readable ("Acme - FY 2026" is emitted unchanged). Applied to text runs only, **never**
  inside code spans/fences; hrefs are encoded separately (Links rule).
  - *Always*: `\` → `\\`; `` ` `` → `` \` ``; `*` → `\*`; `[`/`]` → `\[`/`\]`;
    `<` → `&lt;` and `&` → `&amp;` **when it would start an entity** (`&name;`, `&#…;`) —
    GFM passes raw HTML through, so an unescaped `<img onerror=…>` from a document would
    become live HTML in the frontend (XSS). `<`/`&` escaping applies regardless of
    `html_allowed`: the renderer emits HTML only from its own templates (tables, `<u>`,
    `<br>`), never from document text.
  - *`_`*: escaped only at a word boundary (start/end of a word, i.e. where it could open or
    close emphasis); intraword `snake_case` is left as-is (GFM ignores intraword `_`).
  - *`~`*: escaped only when doubled (`~~`).
  - *`!`, `(`, `)`, `{`, `}`, `+`, `.`, `#`, `-` mid-line*: never escaped — with `[`/`]` always
    escaped, no link/image syntax can form, and these are inert elsewhere.
  - *`|`*: only inside pipe-table cells.
  - *Line-start only* (first non-space chars of a rendered line, including after a hard
    break): `#` (ATX heading), `>` (quote), `-`/`+`/`*` followed by space (bullet), `=`/`-`
    runs (setext underline / thematic break), digits followed by `.` or `)` and a space
    (ordered-list marker → escape the `.`/`)`), 4+ leading spaces (stripped by whitespace
    collapsing anyway).
  - Rules are implemented as one deterministic pass over a rendered line and covered by a
    unit table of tricky inputs (prose with dashes, `1. ` at line start, `snake_case`,
    `<script>`, `a*b*c`, `[x](y)` literal text) plus golden files.

## 5. Extraction paths

### 5.1 DOCX (native only, D4)

`python-docx` opens the package; **lxml walks `word/document.xml` in document order**
(python-docx does not iterate paragraphs/tables in order, nor resolve numbering).

- Body walk: `w:p`, `w:tbl` (recursive nested tables), `w:sdt` content controls (unwrap).
- **Headings**: `w:outlineLvl` (paragraph or style-inherited) and style IDs (`HeadingN`,
  `Title`) — never localized display names. Mapping: `Title`→1, `Heading1`→1 … `Heading6`→6,
  outlineLvl n→n+1 (clamped 1–6); **outlineLvl 9 = body text** (overrides a heading style).
  Numbered headings (numbering on the paragraph or its Heading style) stay headings, with the
  visible number rendered from `lvlText` as text (`# 2.1 Contexte`), never list items.
- **Lists**: `w:numPr` → `numbering.xml`: num→abstractNum, `ilvl`, `numFmt` (bullet vs
  decimal/lowerLetter/upperLetter/lowerRoman/upperRoman → ordered), `lvlText`, `start`,
  restart semantics (`w:num` overrides, `lvlOverride/startOverride`). Counters belong to the
  abstract list (instances continue each other) unless an instance has a `startOverride`;
  `numStyleLink` lists take their levels from the linked numbering style; `numFmt="none"` is
  not rendered as a list.
- **Runs**: bold/italic/underline/strike resolved through direct formatting → character style →
  paragraph style → docDefaults (toggle properties XOR semantics for bold/italic); adjacent
  runs with identical formatting merged. `w:vanish` hidden text skipped.
- **Hyperlinks**: `r:id` → relationship target (external targets read as strings only — never
  fetched; scheme allowlist applied at render time, §4); internal anchors → plain text. Fields: use cached display result (`w:fldSimple` /
  `fldChar` separated runs); bookmarks ignored.
- **Tables**: `gridSpan`→colspan, `vMerge` restart/continue→rowspan; `tblHeader`/first-row
  `tblLook` flag (`firstRow="1"` or legacy bitmask `0x0020`) → `is_header` on the first row
  (§4); nested tables → cell blocks.
- **Images**: `a:blip` r:embed → part bytes, format sniffed, `img_###` in document order;
  alt from `wp:docPr/@descr`. `ocr_embedded_images=true` → each referenced image (anywhere:
  body, table cells, lists, headers/footers, footnotes) through the OCR engine, except
  icon-sized ones (< 48 px side or < 20 000 px) and formats that are not OCR inputs (GIF) or
  do not decode (one `IMAGE_FORMAT_FALLBACK` warning, never a failure). Counts as OCR pages
  for credits; counted in `plan()`, so covered by the quota pre-check, §10.
- **Headers/footers**: default section only (v1). **Footnotes** → `Footnote` blocks (GFM `[^n]`);
  **endnotes** appended + warning.
- **Text boxes** (`w:txbxContent`): text extracted in anchor order → paragraphs +
  `TEXTBOX_FLATTENED` warning.
- **Tracked changes**: accepted view — skip `w:del`, keep `w:ins` (+ warning once).
  Comments, SmartArt, charts, OLE → warning, never fail. OMML equations → plain text
  (`EQUATION_FLATTENED`).
- **Legacy `.doc`** (OLE2 with a `WordDocument` stream) → converted to DOCX by headless
  LibreOffice (`documents/legacy_doc.py`: own process group killed on timeout, throwaway
  profile and work dir, no shell, macros never run), then the DOCX path; warning
  `LEGACY_DOC_CONVERTED`. Other OLE2 containers (.xls, .ppt, encrypted OOXML) stay rejected.
- **`.odt`** (ZIP whose `mimetype` is OpenDocument text) → same LibreOffice conversion, then the
  DOCX path; warning `ODT_CONVERTED`.
- **`.docm`** → `documents/macros.py` removes the VBA parts (`vbaProject.bin`, `vbaData.xml`,
  their relationships) and declares the main part a regular document; macros are never run.
  `check_docx_package` then re-checks the result (it still rejects any package that mentions a
  VBA project). Warning `MACROS_REMOVED`.
- **Reject** encrypted/IRM packages →
  `UNSUPPORTED_FORMAT` (415).
- XML parsing: **hardened lxml parser** — `resolve_entities=False`, `no_network=True`,
  `dtd_validation=False`, `load_dtd=False`, huge_tree=False (see R4).

### 5.2 PDF (hybrid per page, D5)

Libraries: **pypdfium2** (open, page count, encryption check, cheap text presence, rasterize) +
**pdfplumber** (chars/words with font sizes, table finding). Two-stage for performance:
pypdfium2 textpage char counts drive classification; pdfplumber parses **only native-path pages**
(pdfminer is slow; scanned pages skip it entirely).

- **Encryption**: try empty password; fails → `PDF_ENCRYPTED` (422).
- **Limits before heavy work**: `page_count > MAX_PAGES_NATIVE` → 413
  `DOCUMENT_TOO_MANY_PAGES`; after classification `ocr_pages > MAX_PAGES_OCR` → 413
  `DOCUMENT_TOO_MANY_PAGES` (message states how many pages need OCR).
- **Classifier** (`pdf_mode=auto`), per page, on **pypdfium2** data only (textpage chars via
  `get_text_range()`, page objects for image coverage). `chars` = non-whitespace characters.
  OCR if any of (thresholds configurable, unit-tested; initial values):

  | # | Condition | Config | Initial |
  |---|---|---|---|
  | C1 | **little text *and* an image to read**: `chars < MIN_CHARS` AND image objects cover ≥ `IMAGE_MIN_COVERAGE` of page area | `PDF_OCR_MIN_CHARS` / `PDF_OCR_IMAGE_MIN_COVERAGE` | 50 / 0.10 |
  | C2 | **garbage chars**: `chars ≥ 20` AND bad/`chars` > ratio, where *bad* = U+FFFD, Private Use Area (U+E000–U+F8FF, planes 15–16), C0/C1 controls except `\t\n\r`, U+0000 (pdfium's "no Unicode mapping") | `PDF_OCR_GARBAGE_RATIO` | 0.10 |
  | C3 | **noise tokens**: `chars ≥ MIN_CHARS` AND valid-token ratio < ratio, where a token (whitespace-split) is *valid* if it is word-like (letters, optionally with internal `'’-.`, surrounding punctuation stripped) **or number-like** (contains a digit; only digits, `.,:/%-+()` and currency symbols) — so numeric/financial pages pass | `PDF_OCR_MIN_VALID_TOKEN_RATIO` | 0.50 |
  | C4 | **scanned page with a stray text layer**: one image covers ≥ coverage AND `chars < cap` | `PDF_OCR_IMAGE_COVERAGE` / `PDF_OCR_IMAGE_MAX_CHARS` | 0.80 / 200 |

  - Not OCR: a page with few but clean chars and no significant image (title/cover/slide
    pages) → native; a blank page (0 chars, no image) → native, empty, billed as native.
  - CJK: `str.isalpha()` is true for CJK ideographs, and CJK text has no spaces, so a CJK
    line is one long valid word-like token → C3 does not misfire.
  - Known blind spots (documented, `pdf_mode=ocr` is the override): text drawn as vector
    paths (0 chars, no image → classified native/empty); fonts with a wrong-but-plausible
    ToUnicode map (Caesar-shifted letters pass C2/C3).
  - `(cid:NN)` is a pdfminer artifact and never appears in pypdfium2 text, so it is not a
    classifier input. pdfplumber runs later on native pages only: if it yields `(cid:` for
    > `PDF_OCR_GARBAGE_RATIO` of the page's chars, the page stays native (the page limits and
    quota estimate are already fixed) and gets a `TEXT_LAYER_GARBLED` warning suggesting
    `pdf_mode=ocr`.

  `pdf_mode=text` forces native (garbage → warning, best effort); `pdf_mode=ocr` forces OCR.
  Decision recorded in `pages[].method`; triggering rule logged (not in response).
- **Text-layer → IR heuristics** (simple, deterministic, golden-tested):
  - **Lines are assembled from characters** (not pdfplumber's line extraction): vertical
    overlap ≥ 50% clusters a line; spaces where the gap exceeds 0.18 em; each run keeps bold /
    italic (font name), superscript (size < 0.8 × line size and raised) and link (pdfplumber
    hyperlink annotations). Unmapped glyphs (`(cid:N)`) become U+FFFD (a bullet at a line
    start) and raise `TEXT_LAYER_GARBLED`.
  - **Columns from vertical evidence only**: lines are split into fragments at gaps > 1.2 em;
    a gutter is an x band in the middle 40% of the text block crossed by ≤ 25% of the
    fragments, with ≥ 3 fragments on each side, ≥ 3 side-by-side pairs and real text widths
    (median ≥ 15% of the page). A single gap in one line is never a gutter (sparse pages
    stay single-column). Reading order: full-width regions (lines crossing the gutter, and
    lines above/below the side-by-side span) and, per column region, left then right.
    `LAYOUT_AMBIGUOUS` when columns are interrupted mid-page or lopsided (< 1/3).
  - **Paragraphs**: break when the line pitch exceeds 1.25 × the median pitch (glyph boxes
    often overlap, so box gaps are unusable), on size changes > 10%, list markers, heading /
    body switches (multi-line headings of one size stay together), bold switches and
    first-line indents.
  - **Footnotes**: superscript digit marks with a matching note (smaller text, lower 45% of
    the page, starting with the same number) → `FootnoteRef` + `Footnote`; marks without a
    note stay `^n` (a mark never merges into a number).
  - **Headings**: a line is a heading if size > 1.15 × body mode (most common size, weighted
    by char count) or bold and > 1.05 × mode; short lines only (≤ 120 chars, no terminal
    period). The extractor sets `size_hint` = font size; **levels** (max 4) are assigned
    document-wide by `assign_heading_levels()` (§3), shared with the OCR path.
  - **Lists**: bullet glyphs (incl. `●○■◦➢✓` and Symbol-font private-use bullets; non-ASCII
    glyphs may be glued to the text) / `1.` `1)` (also glued before a capital) + indentation →
    ListBlock. Letter and roman markers are lists only as a sequence of ≥ 2 consecutive values
    (a, b / i, ii), so "M. Dupont a signé…" stays a paragraph. Section numbers ("1.2 Titre")
    are not list markers.
  - **Images** on native pages: pypdfium2 image objects covering 0.5–90% of the page →
    `Image` + PNG asset, placed by position (backgrounds and decorations skipped).
  - **Tables**: pdfplumber finder, `lines` strategy first, `text` fallback; accept when
    ≥ 2 rows × 2 cols and cell-fill ratio ≥ 0.5 (confidence check); table region chars removed
    from paragraph flow. `is_header` only from the bold/fill first-row signal (§4 Tables).
  - **Header/footer**: lines repeating in the top/bottom 8% band on ≥ 60% of pages (≥ 2
    pages), compared with digits ignored ("Page 3 / 12" matches "Page 4 / 12") → Header/
    Footer blocks, removed from body. A line that is only a page number ("3", "Page 3",
    "3 / 12") in a band is removed even on a single-page document. The same pass runs on **OCR
    pages too** (over paragraphs and image `ocr_text` in the bands): PP-StructureV3 sometimes
    mislabels a footer (seen as `image` on a degraded scan, paddle-notes §11), and repetition
    across pages is a label-independent signal.
  - De-hyphenate line-end hyphens when the joined word is alphabetic; join wrapped lines with
    a single space.
- **Rasterizer**: pypdfium2, only OCR pages, one at a time, `PDF_RASTER_DPI=200` default;
  per-page pixel budget `PDF_RASTER_MAX_PIXELS=25_000_000` checked **before** rendering
  (scale down DPI to fit, + warning); output PNG bytes → worker (never big numpy pickles).
  pypdfium2 renders RGB → adapter converts to **BGR** (Phase 0 §9) or passes PNG bytes.

### 5.3 OCR adapter (coded from Phase 0 notes — not from memory)

`engines/paddle/adapter.py` is the only module importing `paddleocr`/`paddlex`/`paddle`.
Mapping from **`parsing_res_list`** (list order = reading order; `block_order` is None for
tables/footers — do not sort by it):

Labels in `parsing_res_list` are **not exactly** the layout model's 20 classes: Phase 0 saw
`figure_title` in `parsing_res_list` where the layout class is `figure_table_chart_title`, and
`markdown_ignore_labels` mentions `header_image`/`footer_image`, which are not layout classes.
The mapping therefore covers the 20 layout classes **plus** the known renamed/derived labels;
anything else is "unknown". The Phase 5 adapter test asserts that every label seen in the
committed spike JSON (`tests/fixtures/paddle/`) is mapped explicitly.

| `block_label` | IR | Warning? |
|---|---|---|
| `doc_title` | Heading, level pinned to 1 | – |
| `paragraph_title` | Heading, `size_hint` = median height of the OCR lines inside the bbox; level by `assign_heading_levels()` (§3) — Phase 0 showed the doc title arriving as `paragraph_title`, so the fixed-H2 mapping would flatten title and sections | – |
| `text`, `abstract`, `content`, `reference`, `reference_content`, `aside_text` | Paragraph; then list heuristics (same glyph/number patterns as the PDF path) merge consecutive matching blocks → ListBlock. A block whose first line has a marker is split into one item per marked line (PP-StructureV3 often returns a whole list as one block); unmarked lines continue the previous item | – |
| `figure_title`, `figure_table_chart_title` | Paragraph (caption kept in reading order; no styling invented) | – |
| `algorithm` | CodeBlock (text as recognized, no language) | – |
| `table` | Table from **`block_content`** HTML (§ table sourcing below); empty/unparsable/row-less HTML → Paragraph with the region's text | `UNSUPPORTED_REGION` when unparsable |
| `image`, `chart`, `seal` | Image (crop of the page image by bbox → asset) + `ocr_text` = the recognized lines inside the bbox, one per line (`block_content` when fewer than 2 lines). Phase 0 follow-up: on a degraded scan the page **footer came back as `image`** with its text in `block_content`, so the text must never be dropped (`images=none` keeps it as a paragraph, §4) | – |
| `formula` | Formula(kind="latex") when the formula sub-module is enabled; otherwise Image crop | `UNSUPPORTED_REGION` when disabled |
| `formula_number` | Paragraph (the literal `(n)` as recognized) | – |
| `header`, `header_image` | Header | – |
| `footer`, `footer_image`, `number` (page numbers) | Footer | – |
| `footnote` | Paragraph in reading order — OCR cannot link a footnote to its reference mark, so no `Footnote`/`[^id]` is invented | – |
| anything else | Paragraph + log of the label | `UNSUPPORTED_REGION` |

- **Table sourcing**: the IR table is parsed (hardened lxml HTML parser) from the table
  block's own `block_content` (Phase 0: it contains the same `<html><body><table>…` as
  `pred_html`), so there is no index pairing to get wrong. colspan/rowspan from HTML attrs
  (model output is untrusted: non-numeric → 1, clamped to [1, 64]). The HTML is parsed as
  **UTF-8 explicitly**: libxml2's HTML parser otherwise assumes ISO-8859-1 and turns accents
  into mojibake ("é" → "Ã©");
  `<th>` → `is_header` (never emitted in practice → no header, §4). `table_res_list` is used
  **only for confidence**: the entry whose `cell_box_list` bounding box has the highest IoU
  with `block_bbox` (IoU ≥ 0.5, else no table confidence) supplies `table_ocr_pred.rec_scores`.
- Line joining: `block_content` glues wrapped lines with no separator ("progresséde"); text
  blocks are re-joined from their own `overall_ocr_res.rec_texts` lines (space at a wrap, none
  for CJK, PDF-path de-hyphenation) when those lines reproduce the content exactly up to
  whitespace, else the content is kept. The same lines drive list-item splitting.
- Coordinates: boxes refer to the image the layout model saw. When orientation/unwarping
  ran (`model_settings.use_doc_preprocessor`), crops come from
  `doc_preprocessor_res.output_img`, not the PNG that was sent. Boxes are clamped to the
  image; a degenerate box (< 2 px) yields no crop.
- Confidence: block = mean of `overall_ocr_res.rec_scores` whose line-box center lies inside
  `block_bbox`; tables as above; page mean = all line scores. None when no lines. NumPy
  scalars → Python floats inside the adapter.
- Init settings (server-controlled, env): device, enabled sub-modules, model dir
  (`OCR_MODEL_DIR` → `PADDLE_PDX_CACHE_HOME` set **before** paddle import), `cpu_threads`.
- Per-request options (validated): `language`, `use_doc_orientation_classify`,
  `use_doc_unwarping`, `use_table_recognition`, `use_formula_recognition`,
  `text_rec_score_thresh` [0,1]. Requesting a sub-module disabled at init → `INVALID_OPTIONS`.
- **Languages** (`engines/paddle/languages.py`): public ISO-ish codes → Paddle codes
  (`ja→japan`, `zh→ch`, `zh-Hant→chinese_cht`, `ko→korean`, …) per Phase 0 §7; allowlist
  `OCR_LANGUAGES` validated at startup against `_get_ocr_model_names` (unknown → config error).
  One request = one language; per-worker **LRU** of pipelines (`OCR_MAX_LOADED_LANGUAGES`)
  keyed by **model set** (det, rec): `fr`/`de`/`es`… share one pipeline, so do `ru`/`uk`.
  Evict = `del` + `gc.collect()`, but paddle does not return native memory (measured), so a
  worker that evicted asks to be **recycled**; the supervisor restarts it when its lease
  ends (planned restart: not a crash, no backoff). Codes: Paddle's own keep their
  underscore (`rs_latin`, `chinese_cht`); ISO tags accept `-` or `_`, any case. Latin codes share `latin_PP-OCRv5_mobile_rec`, so mixed
  FR/EN documents should use `fr` (the default, R6) or any other Latin code — **not** `en`,
  which selects the CJK+EN `PP-OCRv5_server_rec` (French accents untested, Phase 0 §7); `ar`/Devanagari/non-ESLAV Cyrillic fall back to PP-OCRv3 mobile
  (exposed in `/v1/capabilities` with a quality note).
- Multi-page assembly: page results concatenated in page order (no `PageBreak` blocks; every
  block carries `page_number`, §4); then `assign_heading_levels()` runs once over the whole
  document; `pages[]` carries method/size/mean_confidence; hybrid PDFs keep native+OCR page
  order.

## 6. Concurrency, timeouts, resources

### 6.1 Why processes for OCR (not threads) — required Phase 1 explanation

1. **Threads cannot be killed.** A hung inference (native code) cannot be interrupted in a
   thread; `CONVERT_TIMEOUT_SECONDS` requires killing the executor → only processes can be
   SIGKILLed and respawned. `ProcessPoolExecutor` alone cannot do per-job kill/respawn → a small
   **custom supervisor** (stdlib `multiprocessing` + pipes; no new dependency, R8).
2. **Paddle threading behaviour.** Paddle releases the GIL in C++ but runs its own intra-op
   thread pool (`cpu_threads`, default 10). Concurrent Python threads would oversubscribe cores
   (workers × cpu_threads) and share Paddle global state; separate processes give clean
   isolation and predictable core budgets (`OCR_WORKERS × cpu_threads ≤ cores`).
3. **Crash isolation.** Native segfaults/OOM kill one worker, not the API; supervisor respawns.
4. **Memory.** Each worker holds a full model set: measured **~1.6 GB after init, 3.6–4.0 GB
   peak** per inference (Phase 0 §8, tables on). Threads would share nothing (each pipeline
   instance has its own predictors) while losing isolation. **GPU**: each worker loads the full
   model set into VRAM (~2–4 GB) → default **1 worker per GPU**; `OCR_DEVICE=gpu:0` selects it.

### 6.2 OcrWorkerPool design

- **Start**: `OCR_ENGINE=paddle` (default; `fake` for demos/tests, `none` = native-only
  server, `/readyz` `not_configured`, OCR-needing documents → `INVALID_OPTIONS`). The app
  lifespan starts the pool in a background thread so `/readyz` answers `loading` during model
  load. `spawn` context; `OCR_WORKERS` processes (default 1). Each verifies the manifest,
  sets `PADDLE_PDX_CACHE_HOME` before imports, cross-checks the language registry against
  the engine, builds pipelines for `OCR_PRELOAD_LANGUAGES`, sends `ready` on its duplex `Pipe`.
- **Readiness** (`/readyz`):
  | Pool state | `/readyz` | `checks.ocr_pool` |
  |---|---|---|
  | initial model load not finished (any worker) | 503 | `loading` |
  | all workers ready | 200 | `ok` |
  | ≥ 1 worker respawning after a kill/crash/recycle, initial load done | **200** | `degraded` |
  | crash-loop (≥ 3 **crashes** in 60 s) or initial load failed / timed out | 503 | `unhealthy` |

  Only unexpected exits count as crashes: a deadline kill (the supervisor doing its job)
  and a recycle are planned, so slow documents cannot take the pool down. Respawns back off
  while crashes accumulate (0 s, 1 s, 2 s, 4 s … 60 s) so a broken model dir never spins. An
  initial load that failed or exceeded `OCR_STARTUP_TIMEOUT_SECONDS` (default 600) recovers
  on its own as soon as a worker reports `ready` (e.g. models installed afterwards).

  Rationale for 200 while respawning: a respawn takes the measured 10–20 s model load
  (Phase 0 §8); native DOCX/PDF requests are unaffected and OCR requests simply wait for a
  lease (bounded by `OCR_QUEUE_WAIT_SECONDS`). Flapping to 503 would make a load balancer or
  orchestrator pull a healthy instance after every OCR timeout. `degraded` is visible to
  monitoring.
- **Unit of admission = one request, which leases one worker exclusively.** A request with
  ≥ 1 OCR unit asks for a worker lease; while it holds the lease it sends its pages **one at a
  time** (bounded memory) to that worker, then releases it. No fan-out of one request over
  several workers, no interleaving of two requests on one worker. That makes the queue limit
  and the kill rule unambiguous and keeps output deterministic.
- **Admission**: FIFO of lease waiters. Waiting requests ≥ `OCR_QUEUE_MAX` (default 8) →
  `SERVER_BUSY` 503 immediately. A waiter not granted a lease within `OCR_QUEUE_WAIT_SECONDS`
  (default 60) → removed from the FIFO, `SERVER_BUSY` 503. Never unbounded queueing.
  `Retry-After` = ceil(OCR pages still pending across leased + waiting requests /
  `OCR_WORKERS` × `OCR_EST_SECONDS_PER_PAGE`), clamped to [1, 120] s;
  `OCR_EST_SECONDS_PER_PAGE` default 30 (Phase 0 CPU measurement), used only for this hint
  and the startup consistency check below.
- **Dispatch**: page job = `(job_id, png_bytes, language, ocr_options)` sent over the leased
  worker's pipe (encoded PNG bytes — never raw numpy). One **receiver thread per worker**
  blocks on `conn.recv()` and resolves the job's `concurrent.futures.Future` (implemented
  with threads, not asyncio futures: `ConversionService.convert()` is synchronous and runs
  off the event loop, so no loop bridging is needed; the blocking thread is disposable).
- **Timeout**: the request deadline is `CONVERT_TIMEOUT_SECONDS` measured from **request
  start** for the native part, **but the OCR clock is restarted when the lease is granted**:
  OCR budget = `CONVERT_TIMEOUT_SECONDS` from lease grant (queue wait is bounded separately by
  `OCR_QUEUE_WAIT_SECONDS`, so waiting never burns OCR budget and a waiter never triggers a
  kill). A watchdog thread checks leased requests' deadlines. On expiry: SIGKILL **the
  worker leased by that request** (it can only be running that request's page) → receiver
  sees EOF → future completes `OCR_TIMEOUT` 504 → lease released → **respawn**. A request that
  times out while still waiting is a 503 (above), never a kill. The receiver thread unblocks
  by pipe EOF — we never need to kill threads.
- **Defaults must be consistent**: `MAX_PAGES_OCR × worst measured s/page` must fit within
  `CONVERT_TIMEOUT_SECONDS`. Phase 0 (CPU, swapping box): 15–40 s/page → 10 pages = 150–400 s,
  which can never finish in 120 s. CPU defaults (R21, approved 2026-12-10 — they replace the
  PROMPT assumed defaults): **`MAX_PAGES_OCR=5`**, **`CONVERT_TIMEOUT_SECONDS=300`**
  (5 × 40 = 200 s + margin). GPU deployments raise `MAX_PAGES_OCR` via env. Settings logs a
  startup warning when `MAX_PAGES_OCR × OCR_EST_SECONDS_PER_PAGE > CONVERT_TIMEOUT_SECONDS`.
  Re-measure on target hardware in Phase 5/8.
- **Crash**: unexpected worker exit → the leasing request fails `CONVERSION_FAILED` 500
  (sanitized), lease released, respawn; repeated crash-loop (≥3 within 60 s) → pool unhealthy, `/readyz` red, `SERVER_BUSY`.
- **Worker loop**: recv page job → LRU-get pipeline (build on miss) → `predict(ndarray BGR)` →
  adapter → IR blocks + PageInfo + warnings (pickled dataclasses, small) → send. Errors caught,
  mapped to codes, sent as `error` messages; paddle objects never leave the worker.
- **Native extraction**: `convert()` runs via `anyio.to_thread.run_sync`; inside it, CPU-bound
  native work (extraction, rasterizing, image decoding, rendering) takes one of
  `NATIVE_MAX_CONCURRENCY` slots (default 4, a semaphore in `ConversionService`). Waiting for a
  lease and OCR never hold a slot, so OCR traffic cannot starve DOCX/text-PDF requests and the
  OCR queue (`OCR_QUEUE_MAX`) really is the OCR bound. Threads can't be killed → native path is bounded by page limits and checks the
  request deadline **between pages/stages** (cooperative); a single pathological page can
  overshoot (documented limitation; limits keep it bounded).
- **Shutdown (SIGTERM)**: uvicorn graceful → stop accepting (readiness off), drain in-flight up
  to `--timeout-graceful-shutdown` (30 s), send `shutdown` to workers, terminate stragglers,
  close DB. Model loading at startup is bounded (`OCR_STARTUP_TIMEOUT_SECONDS`, 600 s) →
  failure = unhealthy (self-recovering, above), not hang.
- **Workers never download models** (paddle-notes §6.1). PaddleX 3.8.0 has no offline flag:
  a model is used iff `<cache>/official_models/<name>/` exists, otherwise it probes 4 hosters
  and downloads (~11 min cold, Phase 0). So:
  - `python -m app.cli download-models` builds each pipeline for every code in
    `OCR_PRELOAD_LANGUAGES ∪ OCR_LANGUAGES` with the server's sub-module settings, then
    writes `<OCR_MODEL_DIR>/manifest.json` = {config fingerprint (paddleocr/paddlex versions,
    enabled sub-modules, language list), model directories present}. It sets `TMPDIR` to
    `<OCR_MODEL_DIR>/.tmp` so PaddleX's temp-dir → cache `shutil.move` is a same-filesystem
    rename: an interrupted download cannot leave a partial model directory that later looks
    complete (a cross-filesystem move copies file by file).
  - Each worker, **before importing paddle**, checks that the manifest exists, matches the
    current fingerprint, and that every listed directory exists. Otherwise it reports
    `start-up load failed` (`/readyz` 503 `unhealthy`, log: "models missing or stale — run
    download-models") within seconds instead of downloading inside the start budget. The
    fingerprint's language list is `OCR_PRELOAD_LANGUAGES ∪ OCR_LANGUAGES`: adding a language
    without re-running download-models fails fast instead of downloading at request time.
  - Phase 5 test: an empty model dir → worker fails fast, no network access attempted.

## 7. Data model & SQLite strategy

Portable SQLAlchemy 2.0 types only; **UTC timezone-aware datetimes** via a `UTCDateTime`
TypeDecorator over `DateTime(timezone=True)`: naive datetimes are rejected on write, values are
normalized to UTC; SQLite stores them as naive UTC (tz re-attached on read), PostgreSQL gets a
real `timestamptz`. UUID string PKs. **Credits are integers** (the formula always `ceil`s), so
`Integer` columns — no Decimal/float arithmetic, no SQLite Decimal warnings.
Alembic is the only schema creator outside tests.

```
usage_records  id UUID-str PK · request_id unique · user_id indexed (token `sub`) · device_id (token `sid`)
               status completed|failed · error_code? · input_format · bytes_in
               page_count · native_pages · ocr_pages · credits Integer
               language? · processing_time_ms int · created_at UTC indexed
               composite index (user_id, created_at)
```

- **No `users`/`api_keys` tables**: accounts, roles and devices live in the e-actes API.
  Migration `f3a91c2d7b58` dropped both tables and their FKs and renamed
  `api_key_id` → `device_id`; history rows are kept (older rows carry legacy local UUIDs).
  No FKs remain on `usage_records`.
- Failed conversions recorded with **credits = 0** (count for rate limits/diagnostics).
- **Connection setup (every connect)**: `PRAGMA journal_mode=WAL`, `PRAGMA busy_timeout=5000`,
  `PRAGMA foreign_keys=ON`, `synchronous=NORMAL`.
- **Transaction discipline**: auth is offline and never touches the DB; quota pre-check =
  one short read; usage = one short insert after. No session alive during extraction/inference.
- Repositories contain no SQLite-specific SQL (PostgreSQL-ready); quota aggregation via
  `SELECT SUM(credits) … WHERE user_id AND created_at >= month_start` (portable).
- **Backups**: `sqlite3 .backup` via `python -m app.cli backup-db` (online-safe); Litestream
  documented as an option. WAL checkpoint on shutdown.

## 8. Auth & security design (e-actes.app DESIGN.md §2; supersedes PROMPT §4 API keys)

- **e-actes DPoP tokens** (`core/dpop.py`): the e-actes API (`api.e-actes.app`) is the
  identity provider; this service verifies its DPoP-bound ES256 access tokens **offline**
  and stores no users, keys or secret. For every request, in this order — any failure of
  1–5 → 401 `INVALID_TOKEN` with `WWW-Authenticate: DPoP error="invalid_token", algs="ES256"`
  and **no detail** on which check failed (the reason goes to the debug log only):
  1. `Authorization: DPoP <jwt>` present — never `Bearer`: a DPoP-bound token must not be
     accepted as a bearer token.
  2. JOSE header: `alg` exactly `ES256`, `typ` exactly `at+jwt`, a `kid` — checked **before
     any key lookup**; `none`, `HS256` and embedded `jwk`/`jku`/`x5u` are ignored, never followed.
  3. Signature by the JWKS entry carrying that `kid` (public P-256 keys only). JWKS cached
     ≤ 10 min; an unknown `kid` refetches at most once per minute (keys rotate daily and on
     every API restart); the fetch runs outside the lock (one thread, requests never queue
     behind it). A failed fetch keeps the last good set for at most 1 h (`STALE_SECONDS`),
     then refuses every token — fail-closed: unknown keys are refused, a network error never
     opens access, a rotated-out key is not trusted indefinitely.
  4. Claims: `iss` = `AUTH_ISSUER`; `aud` contains `AUTH_RESOURCE`; `exp` > now, `nbf` ≤ now
     (≤ 60 s clock skew); `client_id` = `AUTH_CLIENT_ID`.
  5. DPoP proof (exactly one `DPoP` header): `typ` `dpop+jwt`, `alg` `ES256`, a **public**
     P-256 `jwk`, valid signature with it; `htm` = request method; `htu` = `AUTH_RESOURCE` +
     the request path (no query; never derived from `Host`/`X-Forwarded-*`, which a client
     could set); `iat` within ±60 s (PyJWT's own future-`iat` check is off: it has no leeway);
     `ath` = base64url(sha256(the access token)); `jti` single-use (in-memory set, remembered
     5 min, pruned ≤ 1/min, bounded at 50 000 entries — full → refuse); RFC 7638 thumbprint
     of the `jwk` = the token's `cnf.jkt`.
  6. Authorization: `scope` contains `AUTH_SCOPE` (`ocr:convert`) and `roles` intersect
     `AUTH_ROLES` (`CUSTOMER`/`FREEBIE`) — otherwise 403 `INSUFFICIENT_SCOPE` with the
     required `scope` in the `WWW-Authenticate` header.
  7. Identity for logs, rate limits and quotas: `sub` (user UUID) + `sid` (device).
     **The token and the proof are never logged.**
  Accounts, roles, devices and revocation are managed in the e-actes API (password change,
  role removal, account deletion revoke devices there); access tokens live ≤ 5 min, so this
  service needs no revocation check.
- **Ingest limits while streaming**: the raw ASGI body stream is counted *before* any parser:
  Content-Length pre-check, then a byte counter around `receive` aborts with 413 past the
  limit (+1 MB multipart slack) — chunked uploads cannot spool an unbounded body to disk.
  Malformed multipart → 422 `INVALID_REQUEST`. JSON — enforce base64 length ≤
  decoded-limit × 4/3 + slack while reading, `base64.b64decode(validate=True)`;
  `data:` URI prefixes **rejected** with a clear message (R7). Options JSON parsed by the same
  `ConvertOptions` model (extra=forbid → 422).
- **Magic bytes** (never trust extension/MIME): `%PDF-`; ZIP with `[Content_Types].xml`
  declaring the wordprocessingml main part (and **no** vbaProject → else 415); image signatures
  (JPEG FF D8 FF, PNG 89 50 4E 47, BMP 42 4D, TIFF II*/MM*, WebP RIFF….WEBP).
- **ZIP/DOCX safety**: max entries 1000, max total uncompressed 200 MB, max per-entry
  compression ratio 100, entry names checked for absolute paths / `..`, external relationships
  never fetched (hyperlink targets read as strings), hardened lxml parser (§5.1).
- **Images**: frame count checked against `MAX_PAGES_OCR` **before** decoding; every frame's
  width × height checked against `MAX_IMAGE_PIXELS` (default 50 MP) before its pixels are
  decoded → `INVALID_FILE` (explicit check: Pillow's own guard only raises above 2× its global
  limit and only on the first frame; the global is never mutated). EXIF orientation applied.
- **PDF**: page count + per-page pixel budget before rasterizing (§5.2).
- **Logging**: JSON (or text), request IDs, user/device IDs (`sub`/`sid`), sizes, timings, error codes.
  **Never** tokens, proofs, file contents, extracted text. Errors: no stack traces/paths/library/model
  names in responses (mapping table §9.4; details only where safe, e.g. page counts).
- **CORS**: allowlist from `CORS_ORIGINS`, **off by default**. Docs (`/docs`, `/redoc`)
  disableable via `DOCS_ENABLED` (default false in production).

## 9. API contract (v1)

Base: JSON; every response has `X-Request-ID`. Errors: `{"error": {"code","message","request_id","details?"}}`.

### 9.1 Endpoints

| Method | Path | Auth | operationId | Purpose |
|---|---|---|---|---|
| GET | `/v1/me` | token | `getCurrentUser` | `{sub, sid, quota{monthly_credit_limit, credits_used_this_month, credits_remaining}}` (`credits_remaining` null when unlimited) |
| POST | `/v1/convert` | token | `convertDocument` | document → markdown (§9.2) |
| GET | `/v1/usage` | token | `getUsage` | totals, month credits vs quota, per-day series `?from=&to=`, recent requests (paginated `?limit=&offset=`) |
| GET | `/v1/capabilities` | none | `getCapabilities` | formats, languages (+shared-model info), limits, enabled OCR features (`ocr.available=false`, no languages/image formats when `OCR_ENGINE=none`) |
| GET | `/healthz` | none | `healthz` | process alive |
| GET | `/readyz` | none | `readyz` | DB reachable + worker pool loaded |

"token" = `Authorization: DPoP <jwt>` + a fresh `DPoP` proof (§8). `/v1/users` and `/v1/keys`
are gone: accounts, devices and roles are managed by the e-actes API.
CLI (`python -m app.cli`): `download-models`, `backup-db` only.

### 9.2 `POST /v1/convert`

Transports (D3): **multipart** `file` (binary) + `options` (JSON string) · **JSON**
`{"file": {"content": "<base64>", "filename": "x.pdf"}, "options": {...}}` → same `InputDocument`.

`ConvertOptions` (Pydantic, `extra="forbid"`; all optional):

| Field | Type / range | Default |
|---|---|---|
| `language` | allowlisted code | `OCR_DEFAULT_LANGUAGE` |
| `pdf_mode` | `auto\|text\|ocr` | `auto` |
| `images` | `none\|reference\|embed` | `reference` |
| `ocr_embedded_images` | bool | false |
| `include_headers_footers` | bool | false |
| `page_markers` | bool | false |
| `html_allowed` | bool | true |
| `use_doc_orientation_classify` / `use_doc_unwarping` / `use_table_recognition` / `use_formula_recognition` | bool (true while init-disabled → 422 `INVALID_OPTIONS`) | server init value |
| `text_rec_score_thresh` | float [0,1] | 0.0 |

**200** envelope: `id` (`conv_` + uuid hex), `status:"completed"`, `created_at` UTC,
`document{filename, format, page_count, language}`, `markdown`, `pages[{page_number, method,
width, height, mean_confidence?}]` (empty for DOCX), `assets[{id, format, encoding:"base64",
data, page_number}]` (only when `images=reference`), `warnings[{code, message, page_number?}]`,
`usage{native_pages, ocr_pages, credits, processing_time_ms}`.

**`Accept: text/markdown`** (or `?format=md`; `?format=json|md` overrides Accept): body = raw
markdown when `text/markdown` is explicitly acceptable with q > 0 and at least the q of JSON
(`application/json`, `application/*`, `*/*`); headers `X-Request-ID`,
`X-Credits`, `X-Pages-OCR`, `X-Pages-Native`, `X-Processing-Time-Ms`. Errors stay JSON.

### 9.3 OpenAPI

Stable operationIds (above), tags, response models for **every** status code incl. the error
schema; examples: DOCX multipart + JSON requests, scanned-PDF response, hybrid-PDF response,
text/markdown response, each major error. `scripts/export_openapi.py` → committed
`openapi.json`; a test fails on drift. Angular client via `openapi-generator-cli` **in Docker**
(README recipe, not a Python dependency).

### 9.4 Error table (code → HTTP, trigger)

| Code | HTTP | Trigger |
|---|---|---|
| `INVALID_TOKEN` | 401 | any failed check 1–5 of §8 (header, JOSE, signature, claims, proof); `WWW-Authenticate: DPoP error="invalid_token", algs="ES256"`, no detail |
| `INSUFFICIENT_SCOPE` | 403 | valid token without `ocr:convert` or without a `CUSTOMER`/`FREEBIE` role; scope in the `WWW-Authenticate` header |
| `INVALID_BASE64` | 400 | strict decode failure / data: URI prefix |
| `INVALID_REQUEST` | 422 | malformed body/transport (FastAPI/Pydantic validation mapped here) |
| `INVALID_OPTIONS` | 422 | options validation / init-disabled sub-module requested |
| `UNSUPPORTED_LANGUAGE` | 422 | language not in allowlist |
| `UNSUPPORTED_FORMAT` | 415 | magic-byte mismatch, .doc/.docm, encrypted DOCX/IRM |
| `INVALID_FILE` | 422 | corrupted file, decompression bomb |
| `PDF_ENCRYPTED` | 422 | password-protected PDF (empty password failed) |
| `FILE_TOO_LARGE` | 413 | streaming size limit |
| `DOCUMENT_TOO_MANY_PAGES` | 413 | native or OCR page limit (message says counts) |
| `RATE_LIMIT_EXCEEDED` | 429 | per-account window (+`Retry-After`) |
| `USAGE_LIMIT_EXCEEDED` | 402 | quota pre-check estimate exceeds monthly limit |
| `SERVER_BUSY` | 503 | OCR lease FIFO full, lease not granted within `OCR_QUEUE_WAIT_SECONDS`, or pool unhealthy (+`Retry-After`) |
| `OCR_TIMEOUT` | 504 | leased worker killed at the request's OCR deadline (counted from lease grant), respawned |
| `CONVERSION_FAILED` | 500 | extractor/engine failure (sanitized) |
| `INTERNAL_ERROR` | 500 | unexpected (sanitized; logged with request_id) |
| `NOT_FOUND` | 404 | unknown route (framework-level; extension of the PROMPT table) |
| `METHOD_NOT_ALLOWED` | 405 | wrong HTTP method (+`Allow`; framework-level extension) |

Other framework 4xx keep their HTTP status with code `INVALID_REQUEST`; messages always come
from the catalog (never `exc.detail`).

### 9.5 Warning codes
Listed in §3 (IR rules). Warnings never fail a request.

## 10. Credits, quotas, rate limiting

- `credits = ceil(ocr_pages × CREDIT_PER_OCR_PAGE + native_pages × CREDIT_PER_NATIVE_PAGE)`
  (defaults **1.0 / 0.1**). DOCX native "pages" = `ceil(words / DOCX_WORDS_PER_PAGE)` (3000);
  OCR'd embedded images count as OCR pages. Images: each page (incl. multi-page TIFF) = 1 OCR page.
- **Quota pre-check before conversion**, between `plan()` and `execute()` (§2, done by the
  router through `UsageService`, never inside `ConversionService`): `plan.estimated_credits`
  (PDF: from the page classification; DOCX: words + embedded images to OCR; images: frame
  count) → `USAGE_LIMIT_EXCEEDED` 402 if month-to-date + estimate > limit. One check covers
  everything, including DOCX embedded-image OCR. Actual usage recorded after processing
  (short transaction). `USAGE_MONTHLY_CREDIT_LIMIT=0` → unlimited;
  one global setting, no per-user override.
- **Rate limiting**: per-account fixed window on the token's `sub` (`RATE_LIMIT_REQUESTS` / `RATE_LIMIT_WINDOW_SECONDS`,
  proposed 60 / 60 s), in memory behind a `RateLimiter` interface (Redis later). Correct **only
  because uvicorn runs 1 worker** — stated in code + README. Failed requests count.

## 11. Configuration (single pydantic-settings `Settings`)

Validation: ranges/enums, language allowlist checked against the engine registry,
`DATABASE_URL` scheme check (sqlite/postgresql); `AUTH_JWKS_URL` empty → derived from
`AUTH_ISSUER`.
`.env.example` lists every variable with comments. Defaults below; **bold = assumed defaults
flagged for approval** (PROMPT requires flagging; ★ = new proposal from Phase 1).

| Var | Default | Var | Default |
|---|---|---|---|
| APP_ENV | development | OCR_DEVICE | cpu |
| APP_HOST / APP_PORT | 0.0.0.0 / 8000 | OCR_WORKERS | **1** |
| LOG_LEVEL / LOG_FORMAT | INFO / json | OCR_QUEUE_MAX | ★8 |
| DATABASE_URL | sqlite:///./data/app.db | OCR_LANGUAGES | ★en,fr,de,es,it,pt,nl,ru,uk,ar,ja,ko,zh,el,th |
| AUTH_ISSUER | https://api.e-actes.app | OCR_DEFAULT_LANGUAGE | fr (R6, approved) |
| AUTH_JWKS_URL | empty → {issuer}/.well-known/jwks.json | OCR_PRELOAD_LANGUAGES | ★= default language |
| AUTH_RESOURCE | https://ocr.e-actes.app | OCR_MAX_LOADED_LANGUAGES | ★1 (RAM, R5) |
| CORS_ORIGINS | [] (off) | OCR_MODEL_DIR | ./models |
| DOCS_ENABLED | true dev / false prod | OCR_ENABLE_TABLES | true |
| MAX_UPLOAD_SIZE_MB | **25** | OCR_ENABLE_FORMULA | ★false (R2) |
| MAX_PAGES_NATIVE | **100** | OCR_ENABLE_ORIENTATION / _UNWARPING | false / false |
| MAX_PAGES_OCR | 5 (R21, approved; was 10) | OCR_CPU_THREADS | ★8 |
| CONVERT_TIMEOUT_SECONDS | 300 (R21, approved; was 120) | NATIVE_MAX_CONCURRENCY | ★4 |
| OCR_QUEUE_WAIT_SECONDS | ★60 | OCR_EST_SECONDS_PER_PAGE | ★30 |
| PDF_RASTER_DPI | ★200 | RATE_LIMIT_ENABLED | true |
| PDF_RASTER_MAX_PIXELS | ★25_000_000 | RATE_LIMIT_REQUESTS / _WINDOW_SECONDS | ★60 / 60 |
| PDF_OCR_MIN_CHARS / _IMAGE_MIN_COVERAGE | ★50 / 0.10 | CREDIT_PER_OCR_PAGE / _NATIVE_PAGE | **1.0 / 0.1** |
| PDF_OCR_GARBAGE_RATIO / _MIN_VALID_TOKEN_RATIO | ★0.10 / 0.50 | DOCX_WORDS_PER_PAGE | **3000** |
| PDF_OCR_IMAGE_COVERAGE / _IMAGE_MAX_CHARS | ★0.80 / 200 | USAGE_MONTHLY_CREDIT_LIMIT | **0 (unlimited)** |
| MAX_IMAGE_PIXELS | ★50_000_000 | ZIP limits (entries/total MB/ratio) | ★1000 / 200 / 100 |
| AUTH_CLIENT_ID / AUTH_SCOPE | eactes-desktop / ocr:convert | AUTH_ROLES | CUSTOMER,FREEBIE |
| OCR_ENGINE | ★paddle (paddle \| fake \| none) | OCR_STARTUP_TIMEOUT_SECONDS | ★600 |
| OCR_LOW_CONFIDENCE_THRESHOLD | ★0.80 (0 = off) | | |

## 12. Dependency & license table (D12)

Runtime (pinned; versions verified on PyPI 2026-12-10):

| Package | Version | License | Justification |
|---|---|---|---|
| fastapi | 0.167.0 | MIT | HTTP framework (D1) |
| starlette / uvicorn | 1.10.0 / 0.56.0 | BSD-3 / BSD-3 | ASGI server stack (D1); uvicorn `--workers 1` |
| python-multipart | 0.0.34 | Apache-2.0 | required by FastAPI for multipart transport (D3) |
| pydantic / pydantic-settings | 2.14.4 / 2.16.4 | MIT | boundary schemas + Settings (D1) |
| PyJWT[crypto] | 2.15.1 | MIT | ES256 access-token + DPoP-proof verification (e-actes DESIGN.md §2) |
| SQLAlchemy / alembic | 2.1.10 / 1.20.1 | MIT / MIT | ORM + migrations (D1) |
| anyio | 4.16.0 | MIT | thread offload + capacity limiter (§6) |
| python-docx | 1.2.0 | MIT | DOCX package access (D4) |
| lxml | 6.2.1 | BSD-3 | ordered OOXML walk + hardened parser + OCR table HTML parsing |
| pdfplumber | 0.11.11 | MIT | char positions/fonts + table finder (D5) |
| pdfminer.six | 20260107 | MIT | pdfplumber backend (transitive) |
| pypdfium2 | 5.15.2 | BSD-3/Apache-2.0 | PDF open/count/text-check/raster (D5); also paddlex dep |
| Pillow | 13.0.0 | MIT-CMU | image decode/safety, fixtures, crops |
| paddleocr | 3.8.0 | Apache-2.0 | PP-StructureV3 (D7) |
| paddlex[ocr] | 3.8.0 | Apache-2.0 | pipeline backend of paddleocr |
| paddlepaddle | **3.2.2 pinned** | Apache-2.0 | inference engine; 3.3.x CPU regression (Phase 0 §8) |
| opencv-contrib-python | 4.10.0.84 (paddlex pin) | Apache-2.0; **bundles** FFmpeg (LGPL-2.1+), Qt5 (LGPL-3.0), libquadmath (LGPL-2.1), libgfortran (GPL-3.0 + GCC runtime exception), OpenSSL 1.1 (EOL) ⚠ | image ops inside paddlex. Must be the **non-headless** wheel: paddlex's runtime check rejects `-headless` (tested, paddle-notes §1). Bundled libs are unmodified shared objects (LGPL met by notice + replaceability); the EOL OpenSSL 1.1 is a direct dependency only of the bundled FFmpeg `libavformat` (verified with `readelf -d`; `cv2` itself needs only `libavformat`), i.e. network/container I/O for video — never reached by image-only use (inferred from the call path, not audited) |
| numpy / scipy / scikit-learn | 2.3.5 / 1.18.1 / 1.10.0 | BSD-3 | paddlex stack |
| **python-bidi** | 0.6.12 | **LGPL-3.0** ⚠ | paddlex dep (RTL reorder). D12 justification: imported unmodified as a Python module (dynamic-link equivalent), replaceable, no static linking; only exercised for ar/he text. |
| **crc32c** | 2.9.post0 | **LGPL-2.1+** ⚠ | paddlex download checksums; same dynamic-use justification. |
| **cssutils** / **encutils** | 2.15.0 / 1.0.0 | **LGPL-3.0+** ⚠ | pulled in via `premailer` (paddlex `ocr` extra, HTML/Word export helpers we don't call); same dynamic-use justification |
| certifi | 2026.11.20 | MPL-2.0 ⚠ | CA bundle (file-level copyleft, unmodified; SaaS-safe) |
| tqdm | 4.70.1 | MPL-2.0 AND MIT | dual-licensed → MIT chosen |
| cryptography / pycryptodome | (PyJWT[crypto] extra / transitive) | Apache-2.0/BSD-3 / BSD+MIT | ES256 backend of PyJWT; pdfminer + paddlex crypto deps |

No AGPL/GPL runtime dependencies (explicitly no PyMuPDF, pymupdf4llm, pandoc, Ghostscript — D12).
**Dev-only**: pytest 9.2.0 (MIT), httpx 0.29.0 (BSD-3), ruff 0.17.7 (MIT), mypy 2.4.1 (MIT),
numpy 2.3.5 (BSD-3, same pin as the paddle stack: the adapter's ndarray handling is tested
without paddle), **reportlab 5.1.3 (BSD-3)** for PDF fixtures — chosen over fpdf2 because **fpdf2 is LGPL-3.0-only**
(R3). `paddle` extra kept separate in pyproject; default test run needs no paddle (fake engine).

## 13. Docker & deployment

- Multi-stage `Dockerfile`: builder installs pinned wheels into a venv; targets **`cpu`**
  (default, `python:3.13-slim-trixie` — pinned to the Debian release via `ARG BASE_IMAGE`, since the apt names are trixie-specific) and **`gpu`** (same slim base + `paddlepaddle-gpu==3.2.2` from
  the cu126 index — the wheel bundles CUDA 12.6/cuDNN 9.5, so no full CUDA base image is needed;
  R13, build verified in Phase 8). Non-root user, `tini` as PID 1,
  `exec uvicorn app.main:create_app --factory --workers 1 --timeout-graceful-shutdown 30`;
  the paddle image adds `libgomp1` (paddle's OpenMP runtime) and `libgl1 libglib2.0-0t64` (the
  non-headless cv2 links libGL/glib) — all three verified missing from `python:3.13-slim`
  (factory: importing `app.main` has no side effects), healthcheck on `/readyz`.
- Models: **not baked by default**; `python -m app.cli download-models` into the `models`
  volume (`OCR_MODEL_DIR`) at first start / init container; build arg can bake them for
  air-gapped deployments. ⚠ PaddleX downloads HF `main` revisions — for deterministic output,
  deployments should snapshot/bake models (R14).
- Entrypoint: `alembic upgrade head` → optional model download → exec uvicorn.
- `docker-compose.yml`: `api` (CPU) with `data/` + `models/` volumes, env file,
  `restart: unless-stopped`; `gpu` profile overrides build target +
  `deploy.resources.reservations.devices` (nvidia). README: NVIDIA driver ≥550.54.14 (cu126) +
  NVIDIA Container Toolkit, `nvidia-smi` check, why GPU needs more than a standard image.
- Size: CPU image (`WITH_PADDLE=true`) **measured 1.95 GB** (2026-12-11, `python:3.13-slim-trixie`,
  models not baked). Phase 2 gate verified on it: `docker compose up --build` → migrations →
  `/healthz` 200, `/readyz` ready, Docker healthcheck `healthy`, `tini` PID 1, runs as `appuser`,
  and `from paddleocr import PPStructureV3` + `paddle.utils.run_check()` pass in the container.
  Real inference in the container is first exercised in Phase 5 (needs the models volume).

## 14. Testing strategy (PROMPT §10)

- Default `pytest`: **no paddle, no models, no GPU, no network** — fake OCR engine returns
  canned IR. Fixtures generated in code (python-docx DOCX; reportlab text PDFs; Pillow
  "scanned" pages) + small real samples in `tests/fixtures/real/` with license notes.
- **Golden markdown tests** for every DOCX feature (headings, nested lists, numbered restart,
  bold/italic runs, hyperlinks, merged-cell tables, nested tables, images, headers/footers,
  footnotes, page breaks, text boxes, tracked changes) and PDF heuristics (headings, lists,
  tables, 2 columns, header/footer removal, hyphenation, garbage page → OCR classification);
  `--update-goldens` helper regenerates on purpose.
- Unit: DPoP verification (real ES256 tokens/proofs minted by `tests/fixtures/dpop.py`; a
  local `JwksServer` serves the test issuer's JWKS), config validation, base64/size limits,
  magic bytes, zip-bomb, classifier thresholds, renderer (escaping/tables/lists), credits,
  rate limiter.
- Integration (HTTPX+ASGI): DPoP auth (every §8 check, proof replay, scope/role failures),
  both transports × both Accept modes, every reachable error code, usage/quota/rate-limit,
  `SERVER_BUSY`, timeout (fake engine sleeps → worker killed → 504 → next request works).
- Opt-in `@pytest.mark.paddle`: real PP-StructureV3 on FR + EN scanned pages (key phrases +
  table asserted), `pytest -m paddle`.
- `ruff` + `mypy --strict` on `app/`; coverage ≥85% excluding `engines/paddle`.

## 15. Risk list

| # | Risk | Impact | Mitigation |
|---|---|---|---|
| R-1 | paddlepaddle 3.3.x oneDNN regression (Phase 0) | OCR dead on latest | pin 3.2.2; startup smoke inference; watch PR #79916 before upgrades |
| R-2 | RAM: ~4 GB peak/worker; dev box has 5.7 GiB | OOM/swap, slow pages | OCR_WORKERS=1 default; document ≥8 GB/worker; memory-cap tests; formula off by default |
| R-3 | HF `main` model revisions drift | non-deterministic output over time | bake/snapshot models (R14); pin paddleocr/paddlex; golden paddle tests |
| R-4 | LGPL deps (python-bidi, crc32c, cssutils/encutils) + LGPL/EOL libs bundled in the OpenCV wheel (FFmpeg, Qt5, OpenSSL 1.1) | D12 compliance; EOL crypto lib in the image | dynamic-use justification (§12); headless swap ruled out (paddlex rejects it); revisit when paddlex relaxes its OpenCV pin; container scanning will flag OpenSSL 1.1 — document as not reachable |
| R-5 | Classifier false pos/neg (garbled vs empty pages; vector-outlined text and wrong ToUnicode maps are undetectable) | wrong path, wasted credits | number-aware rules (§5.2); thresholds configurable + unit-tested; `TEXT_LAYER_GARBLED` hint; `pdf_mode` override; per-page method exposed |
| R-6 | pdfplumber slow on large/complex pages | timeouts | pypdfium2 pre-pass; pdfplumber only for native pages; page limits; deadline checks |
| R-7 | Native threads can't be killed | deadline overshoot on pathological page | bounded limits; cooperative deadline checks; documented |
| R-8 | SQLite write contention | usage latency (auth no longer touches the DB) | WAL + busy_timeout; short transactions; 1 uvicorn worker |
| R-9 | OCR quality: low DPI, RTL, formulas, merged tables; layout mislabels (footer → `image` on a degraded scan) | imperfect markdown | 200 DPI default; warnings; capabilities exposes limits; PP-OCRv3 fallback note for ar/hi; keep image text; cross-page header/footer detection on OCR pages; real-scan fixtures in Phase 5 (follow-up spike: degraded scan, borderless table and multi-page TIFF all fine, paddle-notes §11) |
| R-10 | Worker crash-loop (bad model dir, OOM) | pool unhealthy | respawn backoff (0/1/2/4…60 s), /readyz red, SERVER_BUSY, self-recovery on `ready`; deadline kills and recycles never count; clear logs |
| R-11 | Single uvicorn worker = SPOF for rate-limit state | horizontal scaling breaks limiter | documented; RateLimiter interface → Redis when scaling out |
| R-12 | Model download at first start (1.1 GB+; HF reachability) | slow/failed cold start | download-models CLI/init container; PADDLE_PDX_MODEL_SOURCE fallbacks; bake option |

## 16. Recommendations & challenges to the prompt (explicit, within the locked stack)

| # | Recommendation | Why |
|---|---|---|
| R1 | **Pin paddlepaddle 3.2.2** (CPU+GPU), not latest 3.3.1 | measured crash (Phase 0 §8); upstream fix unmerged; official docs recommend 3.2.x |
| R2 | **`OCR_ENABLE_FORMULA=false` default** (upstream default is true) | +728 MB download, +~0.2 GB RAM, idle cost on formula-free business docs; opt-in via env; per-request enable → 422 when disabled (prompt rule kept) |
| R3 | **reportlab** (BSD) for PDF fixtures, not fpdf2 | fpdf2 is LGPL-3.0-only; keeps the tree clean even dev-side |
| R4 | **Hardened lxml parser**, not defusedxml | `defusedxml.lxml` is deprecated upstream; lxml already required; explicit parser flags audited in tests |
| R5 | **`OCR_MAX_LOADED_LANGUAGES=1` default**, preload only default language | each pipeline ≈1.6 GB resident (measured); LRU >1 risks OOM on ≤8 GB hosts |
| R6 | `OCR_DEFAULT_LANGUAGE=fr` — **approved 2026-12-10** | prompt leaves it open; `fr` selects the shared Latin model, which also reads English (mixed FR/EN docs), unlike `en` |
| R7 | **Reject** `data:` URI prefixes (vs strip) | stricter, simpler, clear error message; documented choice per PROMPT §4 |
| R8 | **Custom stdlib supervisor** (multiprocessing+pipes), no new dependency | prompt allows a justified small dep; stdlib suffices and keeps the tree lean |
| R9 | IR = **dataclasses**, Pydantic only at the boundary | internal perf + picklability; prompt allows either |
| R10 | **pypdfium2 pre-pass** for classification; pdfplumber only on native pages | pdfminer is slow; scanned pages skip it entirely (big hybrid-PDF win) |
| R11 | Credits as `Integer`; `UTCDateTime` over `DateTime(timezone=True)` | credits are always whole (`ceil`); timestamptz on PostgreSQL, UTC-normalized everywhere |
| R12 | GFM pipe tables **only with a real header signal** (DOCX `tblHeader`/`tblLook firstRow`, PDF bold/filled first row); otherwise HTML (or flattened+warning). **Product decision:** OCR tables will always come out as HTML `<table>` | GFM requires a header; PP-StructureV3 never emits `<th>`; avoids inventing structure (rule 6). Alternative: always treat row 1 as header (pipe tables everywhere, wrong on header-less tables). **Approved 2026-12-10** |
| R13 | GPU image = slim python base + bundled-CUDA wheel (no full CUDA base) | smaller image; wheel bundles CUDA/cuDNN; needs only driver + toolkit; verify in Phase 8 |
| R14 | **Bake/snapshot models** for production determinism | PaddleX fetches HF `main`; revision drift would change output (R-3) |
| R15 | Keep textline-orientation ON (upstream default; 7 MB model), not exposed per-request | cheap, handles rotated lines; prompt's option list unchanged |
| R16 | Add `python-multipart` (Apache-2.0) | required by FastAPI for D3 multipart; was implicit in prompt |
| R17 | **Context-sensitive Markdown escaping** + always escape `<`/entity `&` (§4) | blanket escaping of `- + ! ( )` makes prose unreadable; unescaped `<` is an XSS vector through the frontend |
| R18 | **Link scheme allowlist** (http/https/mailto/#) | document hyperlinks are attacker-controlled (`javascript:`) |
| R19 | **Positional API key parsing**; `public_id` alnum-only (§8) — *superseded by e-actes DPoP auth (DESIGN.md): no local keys* | `token_urlsafe` and the prefix contain `_`; split-on-`_` mis-parses |
| R20 | **OCR admission per request with an exclusive worker lease**; queue wait bounded separately (`OCR_QUEUE_WAIT_SECONDS`); OCR clock starts at lease | per-page queueing made a 10-page PDF exceed `OCR_QUEUE_MAX`; a timeout must never kill another request's job |
| R21 | **`MAX_PAGES_OCR=5`, `CONVERT_TIMEOUT_SECONDS=300`** on CPU (replaces PROMPT assumed defaults — **approved 2026-12-10**) | measured 15–40 s/page: 10 pages can't finish in 120 s |
| R22 | **`plan()` → router quota check → `execute()`** split of `ConversionService` | keeps the service DB-free while honouring the quota pre-check |
| R23 | **Classifier rebuilt on pypdfium2 signals** (PUA/U+FFFD/controls; number-aware token check; low text only counts with an image) | `(cid:` never appears in pypdfium2 text; numeric and sparse native pages were being sent to OCR |
| R24 | **Full OCR label map** + document-wide heading ranking by `size_hint` | spike saw `figure_title` and title-as-`paragraph_title`; unmapped text labels would spam warnings |
| R25 | OCR tables from `block_content`; `table_res_list` only for confidence via bbox IoU | removes fragile index pairing |
| R26 | **No `---` for page breaks**; `page_markers` is the only page separator; cross-page paragraph join on native pages | `---` per page clutters output and splits paragraphs |

Assumed defaults from PROMPT §1 flagged for the record: 25 MB upload, 100 native pages,
**10 OCR pages → 5** and **120 s timeout → 300 s** (R21, approved), credits 1.0/0.1, 3000
words/page, monthly limit 0 (unlimited), registration true-dev/false-prod (registration and
API keys since superseded by e-actes DPoP auth, DESIGN.md). Approved with this
document on 2026-12-10, including the ★ defaults in §11 and R6 = `fr`.

## 17. Phase gates ahead

2 Foundation (compose serves /healthz, tests+lint) → 3 IR/renderer/DOCX goldens → 4 PDF native
goldens + classifier → 5 OCR engine (fake-engine timeout/busy/crash tests; `pytest -m paddle`
on CPU) → 6 API & auth integration → 7 usage/quota/rate-limit → 8 hardening/GPU/docs
(clean compose → register → convert DOCX/text-PDF/scanned-PDF with curl).
**Stop for approval after this document (Phase 0+1 gate).**
