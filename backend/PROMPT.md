# PROMPT — Document-to-Markdown API (PaddleOCR) — v1

You are a senior Python backend architect and engineer. You will design and build a production-minded,
API-key-authenticated SaaS backend that converts **DOCX, PDF and images into structured Markdown**.
You work in phases, with explicit gates. This document is the single source of truth: it supersedes
`PROJECT.md`, which you may consult for background but must not follow where it conflicts with this file.

---

## 0. Mission

> **Given a DOCX, a PDF or an image, return faithful, well-structured GitHub-Flavored Markdown**
> (headings, paragraphs, lists, tables, links, emphasis, images), synchronously, over a REST API.

OCR is a means, not the product. Use native extraction whenever the document already contains text;
use PaddleOCR (PP-StructureV3) only where pixels are the only source of truth.

Success = an Angular frontend (built later) and third-party developers can call one endpoint and get
Markdown they can use without post-editing for typical business documents.

---

## 1. Locked decisions (do not change without asking)

| # | Topic | Decision |
|---|-------|----------|
| D1 | Stack | Python 3.12+, FastAPI, Pydantic v2 + pydantic-settings, SQLAlchemy 2.0, Alembic, SQLite (WAL), Uvicorn, Pytest, HTTPX, Docker + Compose. Modular monolith. |
| D2 | Output | JSON envelope containing a `markdown` string + metadata (section 5). `Accept: text/markdown` (or `?format=md`) returns the raw Markdown body, with usage in response headers. |
| D3 | Input | One endpoint, two transports: `multipart/form-data` (field `file` + optional `options` JSON string) **and** `application/json` with base64 content. Both are normalized into the same internal `InputDocument` before any processing. |
| D4 | DOCX | **Native only** in v1: OOXML → internal Document IR → Markdown. No LibreOffice, no "visual/both/auto" modes. Embedded images may optionally be OCR'd. |
| D5 | PDF | **Hybrid per page**: pages with a usable text layer → native extraction; scanned/garbled pages → PP-StructureV3. Client can force with `pdf_mode: auto \| text \| ocr` (default `auto`). |
| D6 | Images | JPEG, PNG, BMP, TIFF (multi-page TIFF = multiple pages), WebP only if decoding is verified → PP-StructureV3. |
| D7 | OCR engine | **PP-StructureV3** from PaddleOCR 3.x, behind an adapter interface. No PaddleOCR-VL in v1, but the adapter must allow adding it later. |
| D8 | Hardware | **CPU by default, GPU capable.** Same codebase; device chosen by config (`OCR_DEVICE=cpu \| gpu:0`). Docker: CPU image is the default target; GPU image is a separate build target + Compose profile. |
| D9 | Languages | **Multilingual, chosen per request** via `options.language` (e.g. `fr`, `en`, `de`, `es`, `ar`, `ru`, `ja`, `zh`…). Validated against a server allowlist (`OCR_LANGUAGES`). Only affects OCR'd pages; native paths are language-agnostic. |
| D10 | Auth | **API keys only.** No passwords, no JWT, no login endpoint in v1. Every authenticated endpoint uses `Authorization: Bearer <api_key>`. |
| D11 | Storage | Uploaded files and results are **never persisted**. Temp files only when a library needs a path, in a private temp dir, always deleted (try/finally). Only usage metadata goes to SQLite. |
| D12 | Licensing | Project under **AGPL-3.0-only** since January 2027 (was proprietary): **no AGPL/GPL runtime dependencies** (explicitly: no PyMuPDF, no pymupdf4llm, no pandoc, no Ghostscript). Prefer MIT/BSD/Apache; LGPL only if dynamically used and justified. Keep a dependency-license table in the README. |

### Assumed defaults (override via env; flag them in the Phase 1 report)

- Limits: `MAX_UPLOAD_SIZE_MB=25`, `MAX_PAGES_NATIVE=100`, `MAX_PAGES_OCR=10` (per request), `CONVERT_TIMEOUT_SECONDS=120`.
- Credits: `credits = ceil(ocr_pages * CREDIT_PER_OCR_PAGE + native_pages * CREDIT_PER_NATIVE_PAGE)`; defaults `1.0` and `0.1`; DOCX counts as 1 native "page" per 3,000 words (rounded up; configurable). Monthly quota per user `USAGE_MONTHLY_CREDIT_LIMIT` (0 = unlimited).
- Registration: `REGISTRATION_ENABLED` (default `true` in development, `false` in production). An admin CLI always works.

### Non-goals for v1 (do not implement)

Async jobs/webhooks, batch upload, URL inputs, LibreOffice rendering, XLSX/PPTX/HTML/legacy `.doc`,
PaddleOCR-VL, billing/payments, the Angular frontend, password/JWT/OAuth auth, multi-tenant orgs,
storing documents, returning annotated/visualization images, word-level coordinates.

---

## 2. Architecture

```
HTTP (FastAPI routers)
  └─ ingest:  multipart | base64 JSON → InputDocument(bytes, declared_name, size)
       └─ detect:  magic-byte sniffing (never trust extension/MIME) → Format {docx, pdf, image}
            └─ security checks (size, zip-bomb, page count, encryption)
                 └─ ConversionService (orchestrator, no HTTP/DB knowledge)
                      ├─ DocxExtractor        (native OOXML → IR)
                      ├─ PdfTextExtractor     (text-layer page → IR)
                      ├─ PdfPageClassifier    (decides text vs OCR, per page)
                      ├─ PdfRasterizer        (pypdfium2 → page images for OCR)
                      └─ OcrEngine port ──► OcrWorkerPool (separate processes)
                                              └─ PPStructureV3Adapter (only file that imports paddle*)
                      ▼
                 Document IR (format-agnostic blocks)
                      ▼
                 MarkdownRenderer (single GFM renderer for every source)
                      ▼
                 ConvertResponse envelope  ──►  UsageService (short DB transaction, after processing)
```

Key principles:

1. **One intermediate representation, one renderer.** Every extractor produces the same Document IR;
   only `MarkdownRenderer` emits Markdown. This makes output consistent across DOCX/PDF/OCR, and lets
   golden tests target the IR and the renderer separately.
2. **PaddleOCR is isolated.** Only `app/engines/paddle/` imports `paddleocr`/`paddle`. The rest of the
   app depends on an `OcrEngine` protocol that returns IR blocks. Tests use a fake engine.
3. **No DB transaction is open during extraction or inference.** Authenticate (short read + `last_used_at`
   update) → release session → convert → record usage in a new short transaction.
4. **Structured so async jobs can come later**: `ConversionService.convert(InputDocument, ConvertOptions) -> ConversionResult`
   is pure and synchronous; the router only wraps it.

### 2.1 Document IR (define it precisely in Phase 1)

Pydantic or dataclass models, at least:

- `Document { blocks: list[Block], pages: list[PageInfo], metadata: DocMetadata, warnings: list[Warning] }`
- Block types: `heading(level 1–6, inlines)`, `paragraph(inlines)`, `list(ordered, start, items: list[ListItem(blocks, level)])`,
  `table(rows: list[list[Cell(blocks|inlines, colspan, rowspan, is_header)]])`, `image(asset_id, alt, ocr_text?)`,
  `code(text)`, `formula(latex|text)`, `quote`, `page_break`, `header`/`footer` (kept apart from body flow),
  `footnote(id, blocks)`.
- Inlines: `text(bold, italic, underline, strike, code)`, `link(href, inlines)`, `line_break`, `footnote_ref(id)`.
- Each block carries `source: native | ocr` and optional `page_number`, `confidence` (OCR only; never invented).

### 2.2 Markdown rendering rules

- GFM. ATX headings (`#`). `-` for bullets, `1.` for ordered lists with the right start number; nested lists indented with 2/3 spaces according to the marker width.
- Bold `**`, italic `_`, strike `~~`. Underline has no Markdown form: drop it (or `<u>` if `options.html_allowed=true`).
- Tables: GFM pipe table when the table is rectangular, has no merged cells and its cells contain only inline content;
  otherwise an HTML `<table>` (when `html_allowed`, default true) or a flattened pipe table plus a warning.
- Escape Markdown-significant characters in text, without escaping inside code.
- Unicode NFC normalization; collapse runs of whitespace; keep exactly one blank line between blocks.
- Optional page markers `<!-- page: N -->` (`options.page_markers`, default false).
- Headers/footers: removed from the body by default; `options.include_headers_footers=true` emits them in a final section.
- Images (`options.images`): `none` (drop; keep OCR text if any) | `reference` (default: `![alt](asset:img_001)` + base64 in `assets[]`) | `embed` (data URI inline).
- Output must be deterministic: same input + same options → byte-identical Markdown.

---

## 3. Extraction paths

### 3.1 DOCX (native)

- Library: `python-docx` for the package, plus direct `lxml` walking of `word/document.xml`. You need this because
  python-docx does not iterate paragraphs and tables in document order, and does not resolve list numbering.
- Walk the body in order: paragraphs, tables (including nested ones), and `sdt` content controls.
- Headings: style outline level / `Heading N` / `Title` (localized style names: rely on `w:outlineLvl` and style IDs, not English display names).
- Lists: resolve `w:numPr` through `numbering.xml` (abstractNum → `numFmt` bullet vs decimal/letter/roman, `ilvl`, start/restart).
- Runs: bold/italic/underline/strike, including values inherited from styles; merge adjacent runs that share formatting.
- Hyperlinks (relationship targets), bookmarks ignored, fields: use the displayed result text.
- Tables: `gridSpan` → colspan, `vMerge` → rowspan.
- Images: `a:blip` relationships → bytes, real format sniffed, stable `img_###` IDs in document order; `alt` from `wp:docPr/@descr`.
  If `options.ocr_embedded_images=true`, send them through the OCR engine (they count as OCR pages for credits).
- Headers/footers (default section), footnotes/endnotes (v1: footnotes → GFM `[^n]`; endnotes appended).
- Text boxes (`w:txbxContent`): extract their text in anchor order and add a warning.
- Unsupported (return a `warnings[]` entry, never fail): tracked changes (use the accepted view: skip `w:del`, keep `w:ins`), comments, SmartArt,
  charts, OLE objects, equations (OMML → plain text, with a warning).
- Reject `.docm` (macro-enabled), `.doc` and encrypted/IRM files with `UNSUPPORTED_FORMAT`.

### 3.2 PDF

- Libraries: `pypdfium2` (Apache/BSD) for opening, page count, encryption check, text-layer presence and rasterization;
  `pdfplumber` (MIT, on pdfminer.six) for character/word positions, font sizes and table detection. Justify any substitution.
- **Page classifier** (`pdf_mode=auto`), per page: OCR if (a) the page has fewer than N extractable characters relative to its area, or
  (b) the extracted text is garbage (high ratio of `(cid:…)`, U+FFFD, or non-printables, or a low ratio of dictionary-like tokens), or
  (c) a full-page image covers > X % of the page and there is little text. Make the thresholds configurable and unit-tested.
  Record the decision per page in `pages[].method`.
- **Text-layer → IR heuristics** (keep them simple, deterministic and well tested):
  - Line/paragraph grouping by baseline and gap statistics; handle 2-column layouts by x-clustering (best effort, with a warning when the layout is ambiguous).
  - Headings: font-size ranks relative to the body text mode, plus bold; at most 4 levels.
  - Lists: leading bullet glyphs / `1.` `a)` `i.` patterns + indentation.
  - Tables: `pdfplumber` table finder (lines strategy first, text strategy as a fallback, with a confidence check).
  - Repeated top/bottom lines across pages → header/footer.
  - De-hyphenate line-end hyphens; join wrapped lines.
- Encrypted PDFs: open with an empty password if allowed, otherwise `PDF_ENCRYPTED` (422).
- Enforce page limits **before** heavy work: `page_count > MAX_PAGES_NATIVE` → 413; `ocr_pages > MAX_PAGES_OCR` → 413
  `DOCUMENT_TOO_MANY_PAGES` (the message says how many pages need OCR).
- Rasterize only the pages that need OCR, one at a time, at a configurable DPI (default 200), to bound memory.

### 3.3 OCR (PP-StructureV3)

- **Phase 0 spike is mandatory**: install the current PaddleOCR 3.x + PaddlePaddle CPU wheels for Python 3.12, run PP-StructureV3 on a sample
  scanned page, and record in `docs/paddle-notes.md`: exact versions, constructor parameters, `predict()` signature, the real result
  structure (layout labels, `parsing_res_list` or equivalent, table HTML, Markdown helpers), model cache location and its env var,
  per-language model mapping, RAM use and time per page on CPU. **Do not code the adapter from memory; code it from this note.**
- Adapter: map PP-StructureV3 layout regions → IR blocks (doc_title/paragraph_title → heading, text → paragraph, table HTML → IR table,
  figure → image (+ optional OCR text), formula → formula, header/footer → header/footer, list-like text → list via the same heuristics as the PDF path).
  If a region type is unknown, emit a paragraph and log it. Never return PaddleOCR's native objects outside the adapter.
  Convert NumPy types to Python types inside the adapter.
- Server-controlled init settings (env): device, enabled sub-modules (orientation classification, unwarping, table recognition, formula, seal…),
  model directory. Per-request settings exposed in `options` (validated, with ranges): `language`, `use_doc_orientation_classify`,
  `use_doc_unwarping`, `use_table_recognition`, `use_formula_recognition`, `text_rec_score_thresh`. Requesting a sub-module that is disabled at init
  → `INVALID_OPTIONS` (422).
- **Languages**: `OCR_LANGUAGES` (allowlist), `OCR_DEFAULT_LANGUAGE`, `OCR_PRELOAD_LANGUAGES`, `OCR_MAX_LOADED_LANGUAGES` (per-worker LRU
  cache of pipelines). The adapter maps public ISO codes to PaddleOCR language/model identifiers. Document that one request = one language,
  and which languages share a recognition model (e.g. the Latin-script model), so mixed FR/EN documents work with either code.
- `GET /v1/capabilities` exposes the formats, languages, limits and enabled OCR features (useful for the Angular frontend and for clients).

### 3.4 Concurrency, timeouts, resources

- **Uvicorn runs 1 worker.** OCR parallelism comes from a dedicated `OcrWorkerPool` of `OCR_WORKERS` processes (default 1; spawn start method).
  Each process loads its pipelines once at start-up (preloaded languages) and keeps them.
- Explain in Phase 1 why: threads can't be killed on timeout, Paddle's GIL/threading behaviour, and memory per process (each worker = one full
  model set; on GPU each worker uses VRAM, so default 1 worker per GPU).
- Real timeouts: if a job exceeds `CONVERT_TIMEOUT_SECONDS`, kill the worker process, respawn it, and return `OCR_TIMEOUT` (504).
  Implement a small supervisor (multiprocessing + pipes/queues) or use a justified small dependency. `ProcessPoolExecutor` alone cannot do this.
- Admission control: a bounded queue (`OCR_QUEUE_MAX`). When it is full → `SERVER_BUSY` (503) with `Retry-After`. Never queue without a limit.
- Native DOCX/PDF extraction runs in a bounded thread limiter (`NATIVE_MAX_CONCURRENCY`) via `anyio.to_thread`, never on the event loop.
- Pass page images to the workers as encoded bytes (PNG) or shared temp files; never pickle huge NumPy arrays repeatedly.
- `/readyz` is ready only when the worker pool has finished loading its models; `/healthz` = process alive.
- Graceful shutdown on SIGTERM: stop accepting work, let in-flight jobs finish up to a grace period, terminate the workers, close the DB.

---

## 4. Security

- Magic-byte detection (`%PDF-`, ZIP + `[Content_Types].xml` with a wordprocessingml main part, image signatures). Extension and MIME are hints only.
- Body size limits enforced **while streaming** (before full parsing) for both transports; base64 limit = decoded limit × 4/3 + slack;
  strict base64 decoding (`validate=True`), and reject `data:` URI prefixes with a clear message (or strip them; document which).
- ZIP/DOCX: max entries, max total uncompressed size, max compression ratio per entry, no path traversal in entry names, no external
  relationship fetching (don't follow `TargetMode="External"` except to read hyperlink targets as strings), XML parsed with external entities disabled
  (`defusedxml` or a hardened lxml parser).
- Images: Pillow `MAX_IMAGE_PIXELS` set from config; catch decompression bombs → `INVALID_FILE`.
- PDF: page count and per-page pixel budget checked before rasterizing.
- API keys: `secrets.token_urlsafe`; format `{API_KEY_PREFIX}{public_id}_{secret}`. Store `key_prefix` (the public, non-secret part used for lookup) and
  `key_hash` = HMAC-SHA256(server pepper `API_KEY_PEPPER`, full key). Look up by prefix, then compare with `hmac.compare_digest`. Show the plaintext only once.
- Never log keys, file contents or extracted text. Log request IDs, user/key IDs, sizes, timings and error codes.
- Error responses never contain stack traces, paths, library names or model names.
- CORS: configurable allowlist (the Angular origin), off by default.

---

## 5. API contract (v1)

All responses are JSON unless stated otherwise. All errors use the format `{"error": {"code", "message", "request_id", "details?"}}`.
Every response has an `X-Request-ID` header.

### Endpoints

| Method | Path | Auth | Purpose |
|---|---|---|---|
| POST | `/v1/users` | none (only when `REGISTRATION_ENABLED`) | Create a user by email → returns the user + **first API key (plaintext, once)** |
| GET | `/v1/me` | API key | Current user, current key's metadata, quota status |
| GET | `/v1/keys` | API key | List the user's keys (prefix, name, created, last used, expires, active) — never secrets |
| POST | `/v1/keys` | API key | Create a key `{name, expires_at?}` → plaintext once |
| DELETE | `/v1/keys/{key_id}` | API key | Revoke (soft). Revoking the **last active key** → 409 `LAST_ACTIVE_KEY` |
| POST | `/v1/convert` | API key | Convert a document → Markdown |
| GET | `/v1/usage` | API key | Totals, credits used this month vs quota, per-day series (`?from=&to=`), recent requests (paginated) |
| GET | `/v1/capabilities` | none | Formats, languages, limits, OCR features |
| GET | `/healthz`, `/readyz` | none | Liveness / readiness |

Admin CLI (`python -m app.cli`): `create-user`, `create-key`, `list-users`, `deactivate-user`, `revoke-key`. This is how users are recovered and how they are onboarded when registration is disabled.

### `POST /v1/convert`

**Multipart:** `file` (binary, required), `options` (JSON string, optional, validated by the same `ConvertOptions` model).
**JSON:** `{"file": {"content": "<base64>", "filename": "x.pdf"}, "options": {...}}`.

`ConvertOptions` (all optional): `language`, `pdf_mode (auto|text|ocr)`, `images (none|reference|embed)`, `ocr_embedded_images (bool, false)`,
`include_headers_footers (false)`, `page_markers (false)`, `html_allowed (true)`, plus the OCR tuning fields from §3.3. Unknown fields → 422.

**200 response:**

```json
{
  "id": "conv_01J...",
  "status": "completed",
  "created_at": "2026-12-10T18:30:00Z",
  "document": { "filename": "report.pdf", "format": "pdf", "page_count": 3, "language": "fr" },
  "markdown": "# Rapport annuel\n\n...",
  "pages": [
    { "page_number": 1, "method": "text", "width": 595, "height": 842 },
    { "page_number": 2, "method": "ocr",  "width": 1654, "height": 2339, "mean_confidence": 0.94 }
  ],
  "assets": [ { "id": "img_001", "format": "png", "encoding": "base64", "data": "iVBOR...", "page_number": 1 } ],
  "warnings": [ { "code": "TEXTBOX_FLATTENED", "message": "...", "page_number": null } ],
  "usage": { "native_pages": 1, "ocr_pages": 1, "credits": 2, "processing_time_ms": 8421 }
}
```

`pages` is empty for DOCX (no fixed pagination). `assets` is empty unless `images=reference`.
With `Accept: text/markdown`: the body is the Markdown, plus the headers `X-Request-ID`, `X-Credits`, `X-Pages-OCR`, `X-Pages-Native`, `X-Processing-Time-Ms`.

### Error codes (HTTP)

`API_KEY_MISSING` 401 · `API_KEY_INVALID` 401 · `API_KEY_EXPIRED` 401 · `API_KEY_REVOKED` 401 · `USER_INACTIVE` 403 ·
`REGISTRATION_DISABLED` 403 · `EMAIL_ALREADY_REGISTERED` 409 · `LAST_ACTIVE_KEY` 409 · `KEY_NOT_FOUND` 404 ·
`INVALID_BASE64` 400 · `INVALID_REQUEST` 422 · `INVALID_OPTIONS` 422 · `UNSUPPORTED_LANGUAGE` 422 ·
`UNSUPPORTED_FORMAT` 415 · `INVALID_FILE` 422 (corrupted) · `PDF_ENCRYPTED` 422 · `FILE_TOO_LARGE` 413 · `DOCUMENT_TOO_MANY_PAGES` 413 ·
`RATE_LIMIT_EXCEEDED` 429 (+`Retry-After`) · `USAGE_LIMIT_EXCEEDED` 402 · `SERVER_BUSY` 503 (+`Retry-After`) ·
`OCR_TIMEOUT` 504 · `CONVERSION_FAILED` 500 · `INTERNAL_ERROR` 500. Map FastAPI/Pydantic validation errors into this format too.

### OpenAPI

- Stable `operationId`s (`convertDocument`, `listKeys`, …), tags, response models for **every** status code (including the error schema), and examples:
  DOCX request (multipart and JSON), scanned-PDF response, hybrid-PDF response, `text/markdown` response, and each major error.
- `scripts/export_openapi.py` writes `openapi.json`; a test fails if the committed spec drifts from the app.
- Document (in the README) how to generate a TypeScript Angular client with `openapi-generator-cli` (run through Docker, not as a Python dependency).
- Swagger UI at `/docs`, ReDoc at `/redoc`; both can be turned off in production via config.

---

## 6. Data model (SQLite now, PostgreSQL-ready)

- `users`: id (UUID string), email (unique, lowercased), is_active, monthly_credit_limit (nullable → global default), created_at, updated_at.
- `api_keys`: id, user_id FK, name, key_prefix (unique, indexed), key_hash, is_active, expires_at?, last_used_at?, revoked_at?, created_at.
- `usage_records`: id, request_id (unique), user_id FK (indexed), api_key_id FK, status (`completed|failed`), error_code?, input_format,
  bytes_in, page_count, native_pages, ocr_pages, credits, language?, processing_time_ms, created_at (indexed; composite index `(user_id, created_at)`).
- Failed conversions are recorded with credits = 0 (counted for rate limits and diagnostics, never billed).
- Portable types only (no SQLite-specific SQL in the repositories). UTC timezone-aware datetimes. Alembic is the only schema creator outside tests.
- SQLite: WAL, `busy_timeout`, `foreign_keys=ON` set on each connection; `last_used_at` updates throttled (at most once per minute per key) to limit write contention.
  Document backups (`sqlite3 .backup` / Litestream as an option).

## 7. Rate limiting & quotas

- Per-key sliding/fixed window (`RATE_LIMIT_REQUESTS` / `RATE_LIMIT_WINDOW_SECONDS`), in memory. This is correct **only because Uvicorn runs one worker**:
  state that in the code and the README, and keep the limiter behind an interface so Redis can replace it later.
- Monthly credit quota checked **before** conversion (estimate from the page classification, before OCR) and recorded after; a request that would exceed the quota → 402.

---

## 8. Configuration

A single `Settings` (pydantic-settings) with validation (ranges, enums, the language allowlist, the pepper required outside development, a
`DATABASE_URL` scheme check). `.env.example` lists every variable with a comment, including: `APP_ENV, APP_HOST, APP_PORT, LOG_LEVEL, LOG_FORMAT(json|text),
DATABASE_URL, API_KEY_PREFIX, API_KEY_PEPPER, REGISTRATION_ENABLED, CORS_ORIGINS, DOCS_ENABLED, MAX_UPLOAD_SIZE_MB, MAX_PAGES_NATIVE, MAX_PAGES_OCR,
CONVERT_TIMEOUT_SECONDS, PDF_RASTER_DPI, PDF_OCR_MIN_CHARS…, OCR_DEVICE, OCR_WORKERS, OCR_QUEUE_MAX, OCR_LANGUAGES, OCR_DEFAULT_LANGUAGE,
OCR_PRELOAD_LANGUAGES, OCR_MAX_LOADED_LANGUAGES, OCR_MODEL_DIR, OCR_ENABLE_TABLES, OCR_ENABLE_FORMULA, OCR_ENABLE_ORIENTATION, OCR_ENABLE_UNWARPING,
NATIVE_MAX_CONCURRENCY, RATE_LIMIT_ENABLED, RATE_LIMIT_REQUESTS, RATE_LIMIT_WINDOW_SECONDS, CREDIT_PER_OCR_PAGE, CREDIT_PER_NATIVE_PAGE,
DOCX_WORDS_PER_PAGE, USAGE_MONTHLY_CREDIT_LIMIT`.

## 9. Docker

- Multi-stage `Dockerfile` with targets **`cpu`** (default) and **`gpu`** (NVIDIA CUDA runtime base + matching `paddlepaddle-gpu` wheel; record the CUDA/cuDNN versions in the paddle notes).
- Non-root user, `tini` (or `--init`) as PID 1, `exec` Uvicorn with `--workers 1 --timeout-graceful-shutdown`, healthcheck on `/readyz`.
- Models: downloaded into the `models` volume (`OCR_MODEL_DIR`) by an explicit `python -m app.cli download-models` step (on first start or in an init
  container). They are not baked into the image by default; a build arg can bake them for air-gapped deployments.
- `docker-compose.yml`: `api` service (CPU) with volumes `data/` (SQLite) and `models/`, `restart: unless-stopped`, env file;
  a `gpu` profile overriding the build target, with `deploy.resources.reservations.devices` (driver nvidia).
  README: NVIDIA driver + NVIDIA Container Toolkit prerequisites, `nvidia-smi` check, and why GPU does not "just work" in a standard image.
- Migrations run with `alembic upgrade head` at container start (an entrypoint script), before Uvicorn.
- Keep the CPU image as small as practical; report its final size.

## 10. Testing

- The default `pytest` run needs **no Paddle install, no model download, no GPU, no network**. The fake OCR engine returns canned IR blocks.
- Fixtures are **generated in code** (python-docx to build DOCX files; `reportlab` or `fpdf2` as a dev-only dependency to build text-layer PDFs; Pillow to render
  "scanned" pages), plus a few small real-world samples committed under `tests/fixtures/real/` (with a license note).
- **Golden Markdown tests**: `fixture → expected.md` for every DOCX feature (headings, nested lists, numbered restart, bold/italic runs, hyperlinks, merged-cell tables,
  nested tables, images, headers/footers, footnotes, page breaks, text boxes, tracked changes) and for PDF heuristics (headings, lists, tables, 2 columns, header/footer
  removal, hyphenation, a garbage-text page → OCR classification). A helper regenerates the goldens on purpose (`--update-goldens`).
- Unit tests: key generation/hash/verify, config validation, base64/size limits, magic-byte detection, zip-bomb rejection, the page classifier, the IR→Markdown renderer
  (escaping, tables, lists), credit calculation, the rate limiter.
- Integration tests (HTTPX + ASGI): registration, key create/list/revoke/last-key rule, auth failures (missing/invalid/expired/revoked/inactive user),
  convert via both transports and both `Accept` modes, every error code reachable from the API, usage reporting, the quota, rate limiting, `SERVER_BUSY`, and a timeout
  (fake engine that sleeps → worker killed → 504 → next request works).
- Opt-in `@pytest.mark.paddle` tests run real PP-StructureV3 on a scanned FR page and an EN page (asserting key phrases and a table), selected with `pytest -m paddle`.
- `ruff` + `mypy --strict` (or close to it) on `app/`; a coverage target ≥ 85 % on `app/` excluding `engines/paddle`.

## 11. Project layout (adjust only with a stated reason)

```
app/
  main.py                 # app factory, lifespan (DB, worker pool, limiter)
  cli.py
  api/  routes/{users,keys,convert,usage,meta}.py  dependencies.py  errors.py
  core/ config.py security.py exceptions.py logging.py
  db/   base.py session.py models/ repositories/
  schemas/                # public Pydantic API models
  documents/
    ir.py                 # Document IR
    detect.py ingest.py safety.py
    docx/  extractor.py numbering.py styles.py
    pdf/   classifier.py text_extractor.py layout.py tables.py rasterizer.py
    markdown/ renderer.py escape.py
  engines/
    base.py               # OcrEngine protocol
    fake.py
    pool.py               # worker supervisor, timeouts, queue
    paddle/ adapter.py languages.py   # the ONLY paddle imports
  services/ conversion_service.py usage_service.py api_key_service.py user_service.py rate_limit.py
migrations/  tests/{unit,integration,golden,paddle,fixtures}/  docs/  scripts/
Dockerfile docker-compose.yml .dockerignore .env.example alembic.ini pyproject.toml README.md openapi.json
```

---

## 12. Phases and gates

Work strictly phase by phase. At the end of **each** phase, output a short report: *implemented / tests run and results (paste the summary) / deviations and why /
open risks / next phase*. Do not claim something works unless you ran it. **Stop and wait for my approval after Phase 0+1.** For later phases, continue unless a gate
fails or a locked decision would need to change; then stop and ask.

**Phase 0 — Environment & PaddleOCR spike (no app code).**
Check the latest stable versions of paddleocr, paddlepaddle (CPU and GPU), python-docx, pdfplumber, pypdfium2 and FastAPI for Python 3.12, plus their licenses.
Run PP-StructureV3 on 2 sample pages (FR and EN; one with a table). Write `docs/paddle-notes.md` (see §3.3). Gate: the real result structure is documented, and timing/RAM are measured.

**Phase 1 — Design (docs only).** `docs/ARCHITECTURE.md`: the components, the full IR spec, the Markdown rendering rules, the classifier thresholds (initial values),
worker-pool design (threads vs processes trade-offs, GPU memory), the SQLite strategy, the final API contract with schemas, the error table, the dependency + license table,
the risk list. Challenge this prompt where you see a better option inside the stack, and list your recommendations explicitly. **STOP for approval.**

**Phase 2 — Foundation.** pyproject (pinned deps, dev extras, `paddle` extra kept separate), Settings, logging (JSON, request-ID middleware), error framework + handlers,
app factory/lifespan, DB session, Alembic initial migration, health endpoints, CPU Dockerfile + compose skeleton, CI-ready `make test lint`.
Gate: `docker compose up` serves `/healthz`; tests and lint pass.

**Phase 3 — Document IR, Markdown renderer, DOCX extractor.** Library-level only (no HTTP). Golden tests for every DOCX feature in §10. Zip/XML safety.
Gate: all DOCX goldens pass; the renderer is deterministic.

**Phase 4 — PDF native path.** Detection, page counting/encryption, classifier, text-layer → IR heuristics, tables, header/footer removal. Goldens.
Gate: text-layer PDF fixtures produce the expected Markdown; scanned/garbled pages are classified as OCR.

**Phase 5 — OCR engine.** `OcrEngine` protocol, fake engine, worker-pool supervisor (queue, kill-on-timeout, respawn, readiness), PP-StructureV3 adapter coded from the
Phase 0 notes, the language registry/LRU, rasterizer, image inputs, multi-page TIFF, OCR of DOCX embedded images, hybrid assembly that keeps page order.
Gate: the fake-engine tests cover timeout/busy/crash recovery; `pytest -m paddle` passes locally on CPU; time per page is reported.

**Phase 6 — API & auth.** Users (registration + CLI), API keys (generation, HMAC, prefix lookup, expiry, revoke, last-key rule), the auth dependency, `/v1/convert`
(both transports, both Accept modes, streaming size limits), `/v1/me`, `/v1/keys`, `/v1/capabilities`, OpenAPI examples + the export script + the drift test.
Gate: integration tests for all endpoints and the auth/error codes pass.

**Phase 7 — Usage, quotas, rate limiting.** Usage records (short transactions after processing), credits, monthly quota pre-check, the limiter, `/v1/usage` aggregation.
Gate: tests for usage, quota (402) and rate limit (429) pass.

**Phase 8 — Hardening, GPU, docs.** Security review against §4 (write `docs/SECURITY_REVIEW.md` with findings and fixes), resource review (memory under maximum-size
inputs, measured), SIGTERM test, GPU build target + compose profile (build verified; runtime verified if a GPU is available, otherwise say so), README (overview,
architecture, quick start, env reference, Docker CPU/GPU, migrations, creating a user/key with curl and the CLI, convert examples with curl (multipart and base64),
Python and TypeScript client snippets, the response format, error codes, limitations of each extraction path, the license table, how to generate the Angular client,
backups). Gate: clean `docker compose up` from scratch → register → convert a DOCX, a text PDF and a scanned PDF with curl, as shown in the README.

---

## 13. Engineering rules

1. Simple, explicit code; type hints everywhere; no speculative abstractions beyond those named here (the OCR engine port, the rate-limiter interface).
2. Pydantic schemas at the API boundary; the IR is internal and is never exposed raw.
3. No business logic in routers. No paddle imports outside `engines/paddle/`. No DB session open during conversion.
4. Never block the event loop. Never initialize models per request.
5. Each new dependency needs a one-line justification and a license check (D12).
6. Never fabricate confidence, coordinates or structure. When unsure, emit a plain paragraph + a warning.
7. Predictable, documented errors; no internals leaked.
8. When the real behaviour of a library differs from this prompt, trust the library: document the difference and adapt. Don't silently invent APIs.

**Begin with Phase 0, then Phase 1, then stop.**
