# Document-to-Markdown API

Convert **DOCX, PDF and images** (JPEG, PNG, BMP, TIFF incl. multi-page, WebP) to
**GitHub-Flavored Markdown** through a synchronous REST API authenticated with API keys.

- DOCX is read natively: headings, lists, tables, links, footnotes, images.
- Legacy Word `.doc` (97-2003) and OpenDocument `.odt` are converted to DOCX by a headless
  LibreOffice process, then follow exactly the DOCX path (including OCR of embedded images).
  The response says `"format": "doc"` / `"odt"` and carries a `LEGACY_DOC_CONVERTED` /
  `ODT_CONVERTED` warning.
- Macro-enabled Word `.docm`: the macros are removed (never run), then the DOCX path;
  `"format": "docm"` and a `MACROS_REMOVED` warning.
- PDFs are classified page by page. Pages with a usable text layer are extracted natively.
  Scanned or garbled pages go through OCR (PaddleOCR PP-StructureV3), and the results are
  merged back in page order.
- Images are OCR'd page by page.
- Every response reports what was done: page methods, OCR confidence, warnings, and credits.

Design: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) · Engine notes:
[docs/paddle-notes.md](docs/paddle-notes.md) · Security review:
[docs/SECURITY_REVIEW.md](docs/SECURITY_REVIEW.md) · Deployment behind a reverse proxy:
[DEPLOY.md](DEPLOY.md) · Specification: [PROMPT.md](PROMPT.md)

> Monorepo layout: this is the `backend/` project. **Every command below runs from
> `backend/`** (`cd backend` first). CI/CD lives at the repository root in
> [`../.github/workflows/`](../.github/workflows/).

## Contents

1. [Architecture](#architecture)
2. [Quick start (Docker)](#quick-start-docker)
3. [Quick start (development)](#quick-start-development)
4. [Configuration](#configuration)
5. [Docker: CPU and GPU](#docker-cpu-and-gpu)
6. [Database and migrations](#database-and-migrations)
7. [Users and API keys](#users-and-api-keys)
8. [Converting documents](#converting-documents)
9. [Client snippets (Python, TypeScript)](#client-snippets)
10. [Response format](#response-format)
11. [Errors](#errors)
12. [Usage, quotas and rate limiting](#usage-quotas-and-rate-limiting)
13. [Limitations](#limitations)
14. [OpenAPI and the Angular client](#openapi-and-the-angular-client)
15. [Backups](#backups)
16. [Security notes](#security-notes)
17. [Licenses](#licenses)
18. [CI/CD](#cicd)

## Architecture

```
HTTP (FastAPI, uvicorn --workers 1)
  auth (API key, HMAC) → rate limit → streaming ingest (size-limited) → quota pre-check
        │
        ▼
ConversionService (pure, synchronous, runs off the event loop)
  detect (magic bytes) ─┬─ DOCX  → native extractor ──────────────┐
                        ├─ PDF   → page classifier ─┬─ text pages → native extractor
                        │                           └─ scan pages → rasterize → OCR ─┐
                        └─ image → decode frames ──────────────────────────→ OCR ────┤
                                                                                     ▼
                                Document IR (one model for every path) → Markdown renderer
        │
        ▼
OCR worker pool (separate processes): one lease per request, pages sent one at a time,
watchdog kill on timeout, respawn with backoff, readiness states. Paddle lives only there.
```

- **One IR, one renderer.** Every input becomes the same intermediate document model, so the
  Markdown rules (escaping, tables, links, footnotes) are identical whatever the source.
- **OCR is isolated.** Each worker process holds the models (several GB of memory). A stuck page is
  killed and the worker respawned; the API process never imports paddle.
- **No DB transaction during conversion.** Authentication and usage recording are short,
  separate transactions.
- **SQLite (WAL) now, PostgreSQL-ready** (portable SQLAlchemy 2, Alembic migrations).

## Quick start (Docker)

Verified from a clean checkout (Phase 8 gate): register → convert a DOCX, a text PDF and a
scanned PDF with curl.

```bash
cp .env.example .env
# Set a pepper (>= 32 chars) — it signs every API key:
python3 -c "import secrets; print(secrets.token_urlsafe(48))"   # paste into API_KEY_PEPPER
# Optional: fewer OCR languages = fewer models to download (default: 15 languages)
#   OCR_LANGUAGES=fr,en
docker compose up --build -d          # profile from COMPOSE_PROFILES in .env (cpu)
curl http://localhost:8000/readyz     # database ok; ocr_pool "unhealthy" until models exist

# OCR models are not baked into the image: download them once into the `models` volume.
docker compose exec api python -m app.cli download-models   # ~1 min for fr,en; more per language
curl http://localhost:8000/readyz     # -> "ocr_pool": "ok" (the pool recovers by itself)
```

Native conversions (DOCX, PDFs with a text layer) work before the models are downloaded. OCR
requests return `503 SERVER_BUSY` ("OCR is temporarily unavailable") until then.

Then [create a user](#users-and-api-keys) and [convert](#converting-documents).

## Quick start (development)

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"            # add ".[dev,paddle]" for real OCR
make test lint                               # default tests: no paddle, fake OCR engine
.venv/bin/python -m app.cli download-models  # only with the paddle extra
.venv/bin/alembic upgrade head
.venv/bin/uvicorn app.main:create_app --factory --workers 1
```

- `pytest -m paddle` runs the real-engine tests (needs the paddle extra and the models).
- Set `OCR_ENGINE=none` for a native-only server (no OCR), or `fake` for a fake OCR engine
  (demos, front-end work).

## Configuration

All configuration comes from environment variables, or `.env`. Every variable is listed with
comments in [`.env.example`](.env.example) and validated at startup; invalid values stop
the process with a readable message. The ones you are most likely to change:

| Variable | Default | Meaning |
|---|---|---|
| `APP_ENV` | `development` | `production` requires `API_KEY_PEPPER` and turns off registration and docs by default |
| `API_KEY_PEPPER` | — | HMAC secret for API keys, **≥ 32 chars outside development**. Changing it invalidates every key |
| `REGISTRATION_ENABLED` | dev: true, prod: false | public `POST /v1/users` |
| `DOCS_ENABLED` | dev: true, prod: false | Swagger UI `/docs`, ReDoc `/redoc` |
| `CORS_ORIGINS` | empty (off) | comma-separated allowlist |
| `DATABASE_URL` | `sqlite:///./data/app.db` | SQLite (local disk) or PostgreSQL |
| `MAX_UPLOAD_SIZE_MB` | 25 | upload limit, enforced while streaming |
| `MAX_PAGES_NATIVE` / `MAX_PAGES_OCR` | 100 / 5 | per-request page limits (OCR limit sized for CPU) |
| `CONVERT_TIMEOUT_SECONDS` | 300 | native deadline; the OCR budget restarts when a worker is granted |
| `MAX_IMAGE_PIXELS` | 50 000 000 | decompression-bomb guard, per frame |
| `OCR_ENGINE` | `paddle` | `paddle`, `fake` or `none` |
| `OCR_DEVICE` | `cpu` | `cpu`, `gpu` or `gpu:N` |
| `OCR_WORKERS` | 1 | OCR processes. Budget about **4 GB RAM each** (CPU, tables on) |
| `OCR_QUEUE_MAX` / `OCR_QUEUE_WAIT_SECONDS` | 8 / 60 | requests waiting for an OCR worker; beyond → 503 + `Retry-After` |
| `OCR_LANGUAGES` | 15 codes | languages clients may request. **Re-run `download-models` after changing it** |
| `OCR_DEFAULT_LANGUAGE` | `fr` | Latin model, also reads English (use it for mixed FR/EN) |
| `OCR_ENABLE_TABLES` / `_FORMULA` / `_ORIENTATION` / `_UNWARPING` | true / false / false / false | OCR sub-modules (server-side; clients can only turn them off) |
| `NATIVE_MAX_CONCURRENCY` | 4 | concurrent CPU-bound native conversions |
| `RATE_LIMIT_ENABLED` / `_REQUESTS` / `_WINDOW_SECONDS` | true / 60 / 60 | per-key window |
| `CREDIT_PER_OCR_PAGE` / `CREDIT_PER_NATIVE_PAGE` | 1.0 / 0.1 | credits per request = ceil(sum) |
| `USAGE_MONTHLY_CREDIT_LIMIT` | 0 (unlimited) | default monthly quota (a per-user override is possible) |
| `MAX_API_KEYS_PER_USER` | 20 | usable keys per user |
| `LEGACY_DOC_ENABLED` / `LEGACY_DOC_TIMEOUT_SECONDS` | true / 60 | accept `.doc` and `.odt` through LibreOffice (needs `soffice`, present in the image); conversion deadline |
| `OCR_LOW_CONFIDENCE_THRESHOLD` | 0.80 | OCR pages below this mean confidence get an `OCR_LOW_CONFIDENCE` warning (0 = off) |

## Docker: CPU and GPU

`docker-compose.yml` defines two profiles. Exactly one must be active: set `COMPOSE_PROFILES`
in `.env`, or pass `--profile`.

| Profile | Service | Image | Notes |
|---|---|---|---|
| `cpu` | `api` | `ocr-api:cpu` (~1.95 GB) | default |
| `gpu` | `api-gpu` | `ocr-api:gpu` (~8.3 GB) | `paddlepaddle-gpu` 3.2.2 (bundles CUDA 12.6 + cuDNN 9.5). Host: NVIDIA driver ≥ 550.54.14 + Container Toolkit |

```bash
docker compose --profile gpu up --build -d api-gpu   # sets OCR_DEVICE=gpu:0
```

On a GPU, one worker per GPU is the default (2–4 GB of VRAM per pipeline). Raise `MAX_PAGES_OCR`,
since GPU pages take seconds rather than 15–40 s. **Status:** not verified yet. A first build
produced the 8.3 GB image with `paddlepaddle-gpu` 3.2.2 installed. On a host without the NVIDIA
driver, `import paddle` fails with `libcuda.so.1` missing, which is expected there. A full
build check and a runtime check on a GPU machine are still to do.

- **Volumes:** `data` (SQLite) and `models` (OCR models) are named volumes owned by the
  image's non-root user.
- **Container:** `tini` is PID 1. The entrypoint checks the configuration and the data
  directory, applies migrations, then runs `uvicorn --workers 1 --timeout-graceful-shutdown 30`.
  SIGTERM drains in-flight requests and stops the OCR workers.
- **Health:** the healthcheck calls `/readyz`. `/healthz` is liveness only.
- **Production:** run behind a reverse proxy with no published port. See [DEPLOY.md](DEPLOY.md).

## Database and migrations

Alembic owns the schema. The container entrypoint runs `alembic upgrade head` on every start.
Manually:

```bash
.venv/bin/alembic upgrade head                      # apply
.venv/bin/alembic revision --autogenerate -m "..."  # after a model change (review it!)
```

A test fails when the models and the migrations drift apart. For PostgreSQL, set
`DATABASE_URL=postgresql+psycopg://…` and install a driver. SQLite must be on a local disk,
because WAL needs POSIX locks.

## Users and API keys

Keys look like `ocr_<8 hex>_<secret>`. Only the prefix and an HMAC of the key are stored, so
**the plaintext is shown exactly once**. Send it as `Authorization: Bearer <key>`.

**Self-registration** (when `REGISTRATION_ENABLED`):

```bash
curl -s -X POST http://localhost:8000/v1/users \
  -H 'Content-Type: application/json' -d '{"email": "dev@example.com"}'
# -> {"user": {...}, "api_key": {"id": "...", "key": "ocr_0a67b0d3_…", ...}}
export KEY=ocr_0a67b0d3_…
```

**Admin CLI** (always available; the only way when registration is off):

```bash
docker compose exec api python -m app.cli create-user --email dev@example.com   # prints the key once
docker compose exec api python -m app.cli create-key --email dev@example.com --name ci \
  --expires 2027-01-01T00:00:00+00:00
docker compose exec api python -m app.cli list-users
docker compose exec api python -m app.cli deactivate-user --email dev@example.com
docker compose exec api python -m app.cli activate-user --email dev@example.com
docker compose exec api python -m app.cli revoke-key --key-id <id>
```

**Key management with a key:**

```bash
curl -s http://localhost:8000/v1/me   -H "Authorization: Bearer $KEY"   # user, key, quota
curl -s http://localhost:8000/v1/keys -H "Authorization: Bearer $KEY"   # never shows secrets
curl -s -X POST http://localhost:8000/v1/keys -H "Authorization: Bearer $KEY" \
  -H 'Content-Type: application/json' -d '{"name": "laptop", "expires_at": "2027-06-30T00:00:00Z"}'
curl -s -X DELETE http://localhost:8000/v1/keys/<key_id> -H "Authorization: Bearer $KEY"
```

You cannot revoke your last usable key: this returns `409 LAST_ACTIVE_KEY`. Create another key first.

## Converting documents

`POST /v1/convert` accepts two transports, and both use the same options:

```bash
# Multipart (binary upload)
curl -s -X POST http://localhost:8000/v1/convert -H "Authorization: Bearer $KEY" \
  -F file=@report.docx \
  -F 'options={"images": "reference"}'

# JSON + base64 (strict base64, no "data:" prefix)
curl -s -X POST http://localhost:8000/v1/convert -H "Authorization: Bearer $KEY" \
  -H 'Content-Type: application/json' \
  -d "{\"file\": {\"content\": \"$(base64 -w0 scan.pdf)\", \"filename\": \"scan.pdf\"},
       \"options\": {\"language\": \"fr\"}}"

# Raw Markdown body instead of the JSON envelope (usage moves to X-* headers)
curl -s -X POST http://localhost:8000/v1/convert -H "Authorization: Bearer $KEY" \
  -H 'Accept: text/markdown' -F file=@report.pdf -D -          # or ?format=md
```

**Options** (all optional; unknown fields are rejected with `422 INVALID_OPTIONS`):

| Option | Default | Meaning |
|---|---|---|
| `language` | server default (`fr`) | OCR language, e.g. `fr`, `en`, `de`, `ja`, `zh`, `ru`. See `GET /v1/capabilities` |
| `pdf_mode` | `auto` | `auto` (classify each page), `text` (never OCR), `ocr` (OCR every page) |
| `images` | `reference` | `reference` (assets returned base64, Markdown links `img_001`), `embed` (data URIs inline), `none`. In every mode, text recognized inside a picture (ID card, form, stamp) follows it, one line per line |
| `ocr_embedded_images` | `false` | OCR images inside DOCX files (icons are skipped). Each image counts as an OCR page |
| `include_headers_footers` | `false` | keep repeated page headers and footers |
| `page_markers` | `false` | `<!-- page N -->` markers between PDF pages |
| `html_allowed` | `true` | allow HTML for structures GFM cannot express (merged-cell tables, underline) |
| `use_table_recognition`, `use_formula_recognition`, `use_doc_orientation_classify`, `use_doc_unwarping` | server | per-request OCR switches. Turning on a sub-module the server has disabled → 422 |
| `text_rec_score_thresh` | engine | drop OCR lines below this confidence (0–1) |

`GET /v1/capabilities` (no auth) lists formats, languages and the model each one uses,
limits, and the enabled OCR features.

## Client snippets

**Python** (`httpx`):

```python
import httpx

API, KEY = "http://localhost:8000", "ocr_…"
with open("report.pdf", "rb") as fh:
    r = httpx.post(
        f"{API}/v1/convert",
        headers={"Authorization": f"Bearer {KEY}"},
        files={"file": ("report.pdf", fh)},
        data={"options": '{"language": "fr", "images": "none"}'},
        timeout=360,  # OCR can take minutes on CPU
    )
if r.status_code in (429, 503):
    print("retry after", r.headers.get("Retry-After"), "s")
r.raise_for_status()
body = r.json()
print(body["usage"], [w["code"] for w in body["warnings"]])
open("report.md", "w", encoding="utf-8").write(body["markdown"])
```

**TypeScript** (`fetch`, browser or Node ≥ 18):

```ts
const API = "http://localhost:8000";

export async function convert(file: Blob, name: string, key: string): Promise<string> {
  const form = new FormData();
  form.append("file", file, name);
  form.append("options", JSON.stringify({ images: "none" }));
  const res = await fetch(`${API}/v1/convert`, {
    method: "POST",
    headers: { Authorization: `Bearer ${key}`, Accept: "text/markdown" },
    body: form,
  });
  if (!res.ok) {
    const { error } = await res.json(); // {code, message, request_id, details?}
    throw new Error(`${error.code}: ${error.message} (request ${error.request_id})`);
  }
  console.log("credits:", res.headers.get("X-Credits"));
  return res.text();
}
```

Browsers need `CORS_ORIGINS` to include the app's origin. The `X-*` usage headers are exposed.

## Response format

```json
{
  "id": "conv_…",
  "status": "completed",
  "created_at": "2026-12-11T09:18:30Z",
  "document": { "filename": "scan.pdf", "format": "pdf", "page_count": 1, "language": "fr" },
  "markdown": "Page scannée sans couche texte. Deuxième ligne scannée.\n",
  "pages": [ { "page_number": 1, "method": "ocr", "width": 1654, "height": 2339, "mean_confidence": 0.998 } ],
  "assets": [],
  "warnings": [],
  "usage": { "native_pages": 0, "ocr_pages": 1, "credits": 1, "processing_time_ms": 20698 }
}
```

- `pages`: empty for DOCX, which has no fixed pagination. Text pages report points, OCR pages
  report pixels.
- `assets`: populated only with `images=reference`.
- `warnings`: one entry per lossy decision, so nothing is dropped silently. Codes:
  - DOCX: `TEXTBOX_FLATTENED`, `EQUATION_FLATTENED`, `TRACKED_CHANGES_ACCEPTED`,
    `COMMENTS_IGNORED`, `SMARTART_IGNORED`, `CHART_IGNORED`, `OLE_IGNORED`, `ENDNOTES_APPENDED`.
  - Layout and tables: `LAYOUT_AMBIGUOUS`, `TABLE_FLATTENED`, `TABLE_HEADER_ASSUMED`,
    `HEADER_FOOTER_REMOVED`.
  - OCR and images: `OCR_LOW_CONFIDENCE`, `IMAGE_FORMAT_FALLBACK`, `UNSUPPORTED_REGION`.
  - Text and links: `TEXT_LAYER_GARBLED`, `LINK_SCHEME_REMOVED`.
  - Other word formats: `LEGACY_DOC_CONVERTED`, `ODT_CONVERTED` (converted to DOCX first),
    `MACROS_REMOVED` (a `.docm`'s macros were removed, never run).
- **Credits** are whole numbers: `ceil(ocr_pages × 1.0 + native_pages × 0.1)` by default.
  A DOCX's native pages are `ceil(words / 3000)`.

With `Accept: text/markdown`, the body is the Markdown, and these headers carry the rest:
`X-Request-ID`, `X-Credits`, `X-Pages-OCR`, `X-Pages-Native`, `X-Processing-Time-Ms`.

## Errors

Every error uses the same envelope, and every response carries `X-Request-ID`:

```json
{ "error": { "code": "DOCUMENT_TOO_MANY_PAGES", "message": "7 pages need OCR (limit 5).",
             "request_id": "6d8c…", "details": { "ocr_pages": 7, "limit": 5 } } }
```

| Code | HTTP | When |
|---|---|---|
| `API_KEY_MISSING` / `API_KEY_INVALID` / `API_KEY_EXPIRED` / `API_KEY_REVOKED` | 401 | authentication |
| `USER_INACTIVE` / `REGISTRATION_DISABLED` | 403 | account state / registration off |
| `KEY_NOT_FOUND` | 404 | unknown key id (or another user's) |
| `EMAIL_ALREADY_REGISTERED` / `LAST_ACTIVE_KEY` | 409 | conflicts |
| `INVALID_BASE64` | 400 | bad base64, or a `data:` URI |
| `INVALID_REQUEST` / `INVALID_OPTIONS` / `UNSUPPORTED_LANGUAGE` | 422 | validation (details list the fields, never your values) |
| `INVALID_FILE` / `PDF_ENCRYPTED` | 422 | corrupted file / password-protected PDF |
| `UNSUPPORTED_FORMAT` | 415 | not DOCX/DOCM/DOC/ODT/PDF/image by its bytes (`.xls`, `.ods`, GIF…), or `.doc`/`.odt` on a server without LibreOffice |
| `FILE_TOO_LARGE` / `DOCUMENT_TOO_MANY_PAGES` | 413 | size / page limits |
| `USAGE_LIMIT_EXCEEDED` | 402 | monthly credit quota (checked before OCR) |
| `RATE_LIMIT_EXCEEDED` | 429 | per-key rate limit (+ `Retry-After`) |
| `SERVER_BUSY` | 503 | OCR queue full, or OCR temporarily unavailable (+ `Retry-After`) |
| `OCR_TIMEOUT` | 504 | conversion exceeded its time budget |
| `CONVERSION_FAILED` / `INTERNAL_ERROR` | 500 | unexpected failure (details stay in server logs) |

## Usage, quotas and rate limiting

`GET /v1/usage?from=2026-12-01&to=2026-12-31&limit=20&offset=0` returns:
- all-time totals;
- this month's credits against your quota;
- a per-day series;
- recent requests, including failed ones, which cost 0 credits.

- **Quota.** Credits are estimated from the page classification and checked **before** OCR
  runs (402 if the monthly limit would be exceeded). Actual usage is recorded after processing.
- **Rate limit.** A fixed window per API key, in memory. **This is correct only because uvicorn
  runs a single worker (`--workers 1`).** Running several API processes requires the Redis
  implementation of the `RateLimiter` interface (`app/services/rate_limit.py`).

## Limitations

**DOCX**
- Headers and footers: default section only.
- Text boxes, equations and SmartArt are flattened to text, and charts and OLE objects are
  skipped, each with a warning.
- Tracked changes are shown as accepted and comments are ignored.
- There is no page count, so DOCX native pages are estimated from words.

**PDF, native text layer**
- Layout is reconstructed from character positions: columns, headings by font size,
  lists, tables from ruling lines, footnotes, repeated headers and footers.
- Unusual producers can still mislead it. A `LAYOUT_AMBIGUOUS` warning is raised when column
  order is uncertain.
- Text drawn as vector paths, or with a wrong-but-plausible ToUnicode map, is not detected.
  Use `pdf_mode=ocr` for those files.
- Compound hyphens at line ends are removed.

**OCR**
- Speed and memory: 15–40 s per page on CPU, about 4 GB of RAM per worker. Hence the default of 5 OCR
  pages per request.
- Quality depends on the scan, starting with resolution (PDF pages are rasterized at 200 DPI).
- Identity cards and other documents with patterned backgrounds: some background noise is
  read as short junk lines. Such pages get `OCR_LOW_CONFIDENCE`. Uncertain lines are kept so no
  real text is lost; `text_rec_score_thresh` drops them, at the cost of some faint real text.
- Printed forms (a livret de famille, for example) are often read as tables. Labels and values
  can then land in neighbouring cells.
- Footnotes cannot be linked to their reference marks.
- Some languages (Arabic, Devanagari, non-East-Slavic Cyrillic) use the older, less accurate
  PP-OCRv3 models.
- `en` uses the CJK+English model, which does not cover French accents. Mixed FR/EN text
  should use `fr`.

**Images**
- Each frame is one OCR page.
- GIF is not accepted.
- EXIF orientation is applied. For skewed scans, enable `use_doc_orientation_classify` on the
  server.

## OpenAPI and the Angular client

- **The spec:** served at `/openapi.json`, and committed as [`openapi.json`](openapi.json).
  Regenerate the committed copy with `python scripts/export_openapi.py`; a test fails when it
  drifts.
- **What it documents:** stable `operationId`s (`convertDocument`, `listKeys`, …), the error
  envelope for every status code, and request and response examples.

Generate a TypeScript Angular client with `openapi-generator-cli`, run through Docker. It is
not a Python dependency:

```bash
docker run --rm -v "$PWD:/local" openapitools/openapi-generator-cli:v7.10.0 generate \
  -i /local/openapi.json -g typescript-angular -o /local/clients/angular \
  --additional-properties=ngVersion=18,providedIn=root,stringEnums=true
```

The multipart `/v1/convert` body maps to a `Blob` parameter, and `options` is a JSON string.
For `Accept: text/markdown`, call the endpoint with `HttpClient` directly and
`responseType: 'text'`.

## Backups

The SQLite database holds users, key hashes and usage. Models can always be re-downloaded.

```bash
docker compose exec api python -m app.cli backup-db --output /app/data/backup.db  # online-safe
docker compose cp api:/app/data/backup.db ./ocr-$(date +%F).db
docker compose exec api rm /app/data/backup.db
```

`backup-db` uses SQLite's backup API, so the copy is consistent while the API keeps writing.
For continuous replication, use Litestream on the `data` volume. Restore by stopping the
service and replacing `app.db` in the volume. Keep `API_KEY_PEPPER` with your backups: keys
cannot be verified without it.

## Security notes

- **Untrusted input.** Inputs are identified by magic bytes, never by extension or MIME type.
  - DOCX: ZIP limits (entries, total size, compression ratio, path traversal) and a hardened
    XML parser (no entities, no network).
  - PDF: page limits are checked before any heavy work.
  - Images: an exact per-frame pixel budget.
  - Size limits apply to the raw stream, so chunked uploads are covered.
- **Keys.** Keys are hashed with HMAC-SHA256 and compared in constant time. The plaintext is
  shown once. Logs never contain keys, document contents or extracted text.
- **Markdown output.** Link schemes are allowlisted: `javascript:`, `data:` and others are
  removed with a warning. With `html_allowed=true`, some structures are emitted as HTML built
  from escaped text. **Sanitize the Markdown or HTML before rendering it in a browser**
  (for example Angular's `DomSanitizer`, or DOMPurify).
- **Out of scope for the app.** TLS, HSTS and security headers belong to the reverse proxy
  ([DEPLOY.md](DEPLOY.md)).
- Full audit, including open findings: [docs/SECURITY_REVIEW.md](docs/SECURITY_REVIEW.md).

## Licenses

The project's own dependencies are permissive: FastAPI, Starlette, uvicorn, pydantic,
SQLAlchemy, Alembic, anyio and python-multipart are MIT, BSD or Apache-2.0. python-docx,
pdfplumber and pdfminer.six are MIT. pypdfium2 is BSD-3/Apache-2.0, lxml is BSD-3 and Pillow is
MIT-CMU. PaddleOCR, PaddleX and PaddlePaddle are Apache-2.0.
**There are no AGPL or GPL runtime dependencies.** In particular, PyMuPDF, pandoc and
Ghostscript are not used.

The OCR stack brings in some weak-copyleft packages, used unmodified and loaded dynamically:

| Package | License | Why it is acceptable |
|---|---|---|
| python-bidi | LGPL-3.0 | paddlex dependency for RTL text; imported unmodified as a module, replaceable |
| crc32c | LGPL-2.1+ | paddlex download checksums; same |
| cssutils / encutils | LGPL-3.0+ | via premailer (paddlex HTML export helpers, not called); same |
| opencv-contrib-python | Apache-2.0, bundles FFmpeg/Qt (LGPL), libgfortran (GPL + runtime exception), OpenSSL 1.1 (EOL) | required by paddlex (non-headless wheel). Bundled libraries are unmodified shared objects. The EOL OpenSSL is reached only through FFmpeg network I/O, never by image-only use (accepted risk, tracked) |
| certifi | MPL-2.0 | CA bundle, unmodified |
| LibreOffice Writer (`libreoffice-writer-nogui`, Debian package) | MPL-2.0 | converts `.doc` and `.odt` to DOCX; run unmodified as a separate process, never linked |

The full pinned table with justifications is in
[docs/ARCHITECTURE.md §12](docs/ARCHITECTURE.md#12-dependency--license-table-d12).
Development only: pytest, httpx, ruff and mypy are MIT or BSD. reportlab (BSD-3) builds test
PDFs; fpdf2 is avoided because it is LGPL-3.0.

## CI/CD

GitHub Actions ([`../.github/workflows/`](../.github/workflows/), at the repository root). The
backend workflows run only when `backend/` or the workflows change:

| Workflow | Trigger | What it does |
|---|---|---|
| `ci.yaml` | pull requests to `main`, called by `build.yaml` | ruff + format + mypy (`make lint`), the full test suite with coverage (`make test`, fake OCR engine, migrations, OpenAPI drift, SIGTERM), actionlint. On PRs it also builds the CPU image and runs `scripts/ci_smoke.sh` |
| `build.yaml` | push to `main`, tags `vX.Y.Z`, manual | CI, then builds the CPU image, **smoke tests it before pushing**, then pushes to `ghcr.io/<owner>/<repo>`: `:main`, `:sha-<12>`, and for tags `:X.Y.Z`, `:X.Y`, `:latest`. Manual `gpu: true` also builds and pushes the GPU image (build only; hosted runners have no GPU) |
| `paddle.yaml` | weekly, manual | the real PP-StructureV3 tests (`pytest -m paddle`) on CPU, with cached fr+en models; per-page timings in the job summary |
| `e2e.yaml` | after each deploy (manual: `gh workflow run e2e.yaml`), daily | the e2e suite (`pytest -m e2e`) against the live deployment, with the `OCR_E2E_KEY` secret and the `OCR_E2E_URL` variable |
| `cleanup-ghcr.yaml` | weekly, manual | deletes untagged image versions; keeps the last 20 tagged ones |
| `dependabot.yml` | weekly | actions, pip and the Docker base. The paddle stack and the Debian base are excluded on purpose: both are upgraded by hand |

**The smoke test** (`scripts/ci_smoke.sh <image>`; run it locally against any image) checks
three things:
- the OCR stack imports inside the image, so the system libraries are present;
- a native-only container migrates, becomes ready, registers a user and converts a DOCX through
  both transports;
- a paddle container without models fails fast with the `download-models` hint and never
  downloads anything.

**End-to-end against a deployment** (opt-in, real HTTP and real models). Each conversion costs
credits on the key's account, so use a dedicated account:

```bash
OCR_E2E_URL=https://ocr.e-actes.app OCR_E2E_KEY=ocr_… .venv/bin/pytest -m e2e -s tests/e2e
```

It covers every input family through both transports and both response modes:
- DOCX: LibreOffice and Word.
- PDF with a text layer: one page compared exactly to its committed golden output, and a
  two-column page.
- Scanned: an image-only scanned PDF, a degraded photo, a 2-page TIFF and a borderless table.
- A hybrid PDF (one text page, one scanned page).

It also covers the main error paths and checks that usage was recorded. Per-request timings
are printed at the end. Assets are in `tests/e2e/assets/`, and the PDFs there are regenerated
by `tests/e2e/make_assets.py`.

Release: `git tag v1.0.0 && git push origin v1.0.0`. Deploying a published image:
[DEPLOY.md](DEPLOY.md#using-the-ci-built-images).
