# Security review — Phase 8 (PROMPT §4 checklist)

Date: 2026-12-11 · Scope: full application code at Phase 8 · Method: item-by-item audit of
PROMPT §4 against the implementation, plus targeted tests and measured resource probes.
Verdicts: ✅ implemented & tested · ⚠️ implemented with documented caveat · 🔧 fixed in this phase ·
❗ open finding (needs a decision, §6).
**Update 2026-12-21:** authentication changed from API keys to e-actes DPoP-bound ES256 tokens
(e-actes.app `DESIGN.md` §2). §2 is rewritten for the new design; key/pepper/registration
findings below are marked superseded, kept for the audit history.

## 1. Input detection & limits

| Item | Verdict | Evidence |
|---|---|---|
| Magic-byte detection; extension/MIME never trusted | ✅ | `app/documents/detect.py` (`%PDF-`, ZIP+`[Content_Types].xml`+`word/document.xml`, image signatures, OLE rejection); tests `test_detect.py` |
| Body size enforced **while streaming**, both transports | ✅ | `convert.py::_limited_request` wraps the ASGI `receive` with a running byte counter **before any parser sees the body** (chunked uploads cannot spool unbounded multipart); Content-Length pre-check; multipart file also chunk-read against the exact limit; JSON limit = decoded×4/3 + 64 KB slack. Tests: `test_file_too_large_*` |
| Strict base64 (`validate=True`); `data:` URI rejected with clear message | ✅ | `convert.py::_read_json`; R7 decision documented; tests `test_invalid_base64`, `test_data_uri_rejected`. Caveat: MIME-style line breaks inside base64 are rejected (strict) — documented |
| ZIP: max entries / total uncompressed / per-entry ratio | ✅ | `safety.py::check_zip_safety` (1000 / 200 MB / 100×, from Settings); runs **before** python-docx opens the package; tests `test_zip_bomb_ratio`, `test_too_many_entries`, `test_total_uncompressed_limit` |
| ZIP path traversal | 🔧✅ | Checked absolute/`..`/drive-letter names; **fixed this phase**: backslash-separated `..` now normalized before the check (defense in depth — parts are never extracted to disk anyway). Test extended |
| No external relationship fetching | ✅ | DOCX hyperlink targets read as strings only (`extractor.py`, `rel.is_external` → `target_ref`); XML parser `no_network=True`; no code path fetches URLs from documents |
| XML external entities disabled | ✅ | `safety.py::hardened_parser` (`resolve_entities=False, no_network=True, load_dtd=False, dtd_validation=False, huge_tree=False`); python-docx 1.2's own parser already uses `resolve_entities=False` (verified Phase 3); OCR table HTML via `HTMLParser(no_network=True)`; test `test_hardened_parser_no_entity_expansion` |
| Image decompression bombs | ✅ | `image_extractor.py`: frame count checked against `MAX_PAGES_OCR` **before** any decode; every frame's width × height checked against `MAX_IMAGE_PIXELS` (50 MP) before its pixels load — an explicit check, because Pillow's own guard only raises above 2× its global limit and only on frame 0; the Pillow global is never mutated. Tests `test_pixel_budget_is_exact_not_doubled`, `test_every_frame_is_pixel_checked`, `test_frame_count_checked_before_any_decoding` |
| PDF page count + per-page pixel budget before rasterizing | ✅ | `classifier.py` (limits before heavy work, 413 with counts), `rasterizer.py` (DPI scaled down to fit `PDF_RASTER_MAX_PIXELS`, warning); measured below |
| `.docm` / `.doc` / encrypted / IRM rejection | ✅ | `safety.py::check_docx_package` (vbaProject/macroEnabled content types, OLE signature); PDF empty-password attempt then `PDF_ENCRYPTED` (pdfium err code 4); tests |

## 2. Auth (e-actes DPoP tokens — supersedes the Phase 8 API-key audit)

Contract: e-actes.app `DESIGN.md` §2 · implementation: `core/dpop.py`, `api/dependencies.py` ·
tests mint **real** ES256 tokens/proofs (`tests/fixtures/dpop.py`) against a local `JwksServer`.

| Item | Verdict | Evidence |
|---|---|---|
| Offline ES256 verification of the access token (`typ` `at+jwt`); no DB, no shared secret | ✅ | `DpopAuthenticator`: PyJWT `decode(algorithms=["ES256"], audience=AUTH_RESOURCE, issuer=AUTH_ISSUER, leeway=60)`, requires `exp/iss/aud/sub/sid/client_id/cnf`; `client_id` must equal `AUTH_CLIENT_ID` |
| `Bearer` never accepted | ✅ | `_access_token` requires the `DPoP` scheme — a bound token presented as bearer is refused |
| JOSE header checked **before any key lookup** | ✅ | `_token_header`: `alg` exactly ES256, `typ` exactly `at+jwt`, `kid` present; `none`, HS256 and embedded `jwk`/`jku`/`x5u` ignored, never followed |
| JWKS fail-closed | ✅ | `JwksKeys`: cache ≤10 min, unknown-`kid` refetch ≤1/min, fetch outside the lock; a failed fetch keeps the last good set ≤ 1 h, then refuses all (unknown keys refused, never accepted); only **public P-256** keys with a `kid` are parsed |
| Proof: exactly one `DPoP` header, `typ` `dpop+jwt`, ES256, public P-256 `jwk`, valid signature | ✅ | `DpopProofs._only_proof/_header/_public_p256/_claims` (a private `d` member is rejected) |
| Proof bound to the request: `htm`/`htu`/`iat` ±60 s/`ath` | ✅ | `DpopProofs.verify`; `htu` = `AUTH_RESOURCE` + path (no query; no `Host`/`X-Forwarded-*` header trusted); `iat` window checked by us both ways (PyJWT's future-`iat` check, which has no leeway, is off) |
| Proof bound to the token: RFC 7638 thumbprint = `cnf.jkt` | ✅ | `_thumbprint` (canonical crv/kty/x/y JWK, sha256, base64url) compared to the token's `cnf.jkt` |
| Single-use `jti`, bounded replay set | ✅ | In-memory set, 5 min retention, pruned ≤1/min, capped at 50 000 entries — full → refuse (closed, never open) |
| Scope + role authorization | ✅ | `_check_scope_and_roles`: `ocr:convert` + `CUSTOMER`/`FREEBIE`, else 403 `INSUFFICIENT_SCOPE` with the scope in `WWW-Authenticate` |
| 401 without detail; token/proof never logged; no secret stored by this service | ✅ | `_invalid_token` returns a generic `INVALID_TOKEN` + `WWW-Authenticate: DPoP error="invalid_token", algs="ES256"`; the reason is a debug-log string only. No users/api_keys tables (migration `f3a91c2d7b58`), no pepper in `.env` |
| No DB session open during conversion | ✅ | `require_auth` is fully offline (no session); usage recorded after processing in separate short transactions |
| Request IDs server-generated | ✅ | `api/middleware.py`: uuid4 per request; client-supplied IDs only a sanitized log hint (`[A-Za-z0-9._-]{1,64}`), never the response/DB key — prevents replay/log injection |

## 3. Output & information hygiene

| Item | Verdict | Evidence |
|---|---|---|
| Never log tokens/proofs, file contents, extracted text | ✅ | Audit of all `logger.*` call sites: structured event names + safe extras only (sizes, timings, codes, labels; DPoP denials log a reason string, never the token or proof). Tracebacks go to server logs only (`logger.exception`), never responses |
| Errors: no stack traces/paths/library/model names | ✅ | Static catalog messages (`core/exceptions.py`); validation details stripped to `loc/msg/type` (no input values — tested with a secret); catch-all 500 sanitized |
| Every response has `X-Request-ID` (incl. errors) | ✅ | Middleware + error handlers; tested |
| Link schemes in output allowlisted | ✅ | `escape.py::safe_href` — browser-style parsing (entity-decoded, control-stripped, case-insensitive): `javascript:`/`data:`/`vbscript:`/`file:`/relative → dropped + `LINK_SCHEME_REMOVED` warning; `http/https/mailto/#` kept |
| CORS off by default; configurable allowlist | ✅ | `CORS_ORIGINS=[]`; expose-headers limited to the documented `X-*` set |
| Docs disabled in production | ✅ | `DOCS_ENABLED` env-resolved (false in production) |
| CSRF | ✅ n/a | DPoP-header auth (`Authorization: DPoP` + a per-request proof), no cookies/sessions |
| SQL injection | ✅ | SQLAlchemy Core/ORM parameterized throughout; no raw SQL strings |
| Pickle IPC | ⚠️ | Worker pipes pickle IR dataclasses — **trusted internal processes only**; never unpickle external data (documented in `pool.py`) |
| HTML output (`html_allowed=true`) | ⚠️ | Emitted HTML tables/`<u>` are produced from escaped text; **downstream renderers (Angular) must still sanitize** — documented in README limitations |

## 4. Availability & resources

| Item | Verdict | Evidence |
|---|---|---|
| OCR timeouts: kill worker, respawn, 504 | ✅ | Pool watchdog SIGKILL at lease deadline; fake-worker tests + API-level 504 test; next request works |
| Bounded admission (`OCR_QUEUE_MAX`, `OCR_QUEUE_WAIT_SECONDS`) → 503 + Retry-After | ✅ | FIFO lease waiters; never unbounded; tests |
| Crash-loop → unhealthy, `/readyz` red | ✅ | ≥3 **crashes**/60 s (deadline kills and recycles excluded, so slow documents cannot take the pool down); respawn backoff 0/1/2/4…60 s; self-recovery when a worker reports ready; while unhealthy, OCR requests get 503 "OCR is temporarily unavailable" + `Retry-After: 30` 🔧 (was a misleading "queue is full") |
| Native work bounded, off the event loop | ✅ | Service `BoundedSemaphore(NATIVE_MAX_CONCURRENCY)` around CPU-bound sections only; route runs convert via `anyio.to_thread`; OCR waits never hold a native slot |
| Rate limiting + quota pre-check | ⚠️❗ | Fixed window per account (token `sub`) on `/v1/convert` (429 + Retry-After); quota estimate checked **before OCR** (402, unbilled failure record); single-worker assumption documented, Redis-ready interface. Open: concurrent requests can overshoot the quota, the PDF check runs after native extraction, other endpoints are not rate-limited (§6 O1–O4) |
| Graceful shutdown | ✅ | uvicorn `--timeout-graceful-shutdown 30`, tini PID 1, pool shutdown message + terminate; **SIGTERM test added** (`test_sigterm.py`: real server, clean exit 0 + `shutdown_complete`) |
| Workers never download models | ✅ | Manifest fingerprint verified **before** paddle import; fail-fast tested (`test_fail_fast_missing_manifest`, <20 s, no network) |

### Measured resource review (max-size inputs, `scripts/resource_probe.py`, fake engine; re-run 2026-12-11 on the final code, same results ±1 MB)

| Scenario | Input | Result | Peak RSS |
|---|---|---|---|
| Max DOCX (10 noise images + 120 paragraphs) | 24.4 MB (limit 25) | 2 native "pages", 37 ms | **152 MB** |
| Max native PDF (100 pages × 40 lines) | 0.1 MB | 100 pages, 12.2 s (~122 ms/page) | **79 MB** |
| Max OCR PDF (5 scanned pages, rasterized one at a time) | 0.1 MB | 5 OCR pages, 0.4 s (fake engine) | **119 MB** |
| Max image (7000×7000 = 49 MP, under the 50 MP guard) | 0.2 MB | 1 OCR page, 1.4 s | **624 MB** |
| Real OCR worker (Phase 0, tables on, CPU) | A4 @200 DPI | 15–40 s/page | **3.6–4.0 GB** |

Conclusions: the API process stays < ~700 MB even at maximum inputs (49 MP image decode
dominates); OCR memory lives in the worker processes (≥8 GB host recommended per worker).
100-page native PDF ≈ 12 s ≪ 300 s timeout; 5 OCR pages worst case ≈ 200 s on the Phase 0
box — the R21 defaults (5 pages / 300 s) are consistent. The 49 MP image PNG re-encode is
the main API-process spike; `MAX_IMAGE_PIXELS` is configurable downward for small hosts.

## 5. Findings fixed in this phase

1. 🔧 ZIP traversal check now normalizes backslashes before testing (`safety.py` + test).
1. 🔧 **`.env.example` inline comments after empty values** (found by the clean-install gate):
   Docker Compose reads `KEY=   # note` as the value `# note`. A fresh `cp .env.example .env`
   failed validation (`REGISTRATION_ENABLED`, `DOCS_ENABLED`, `OCR_PRELOAD_LANGUAGES`) — and,
   worse, an operator who forgot `API_KEY_PEPPER` got the 60-char comment text as the pepper,
   which passes the ≥32-char check. Comments moved to their own line; a test forbids the
   pattern (`test_env_example_has_no_inline_comment_after_empty_value`).
   *Superseded in part by the e-actes DPoP auth change: `API_KEY_PEPPER` and
   `REGISTRATION_ENABLED` no longer exist; the empty-value comment rule and its test remain.*
1. 🔧 SIGTERM test: uvicorn ≥ 0.29 completes the graceful shutdown and then re-raises the
   signal (exit status −15 by design); the test now asserts the shutdown path ran
   (`Application shutdown complete` + our `shutdown_complete`) instead of exit code 0.
1. 🔧 OCR unavailable (models missing/stale, crash loop) now answers a truthful 503 message
   with `Retry-After: 30` instead of "OCR queue is full".
2. 🔧 (Phase 6/7 carry-ins verified here) `get_session` Request annotation; options
   validation precedence; `case()` construct; quota hook placement before OCR leases.

## 6. Open findings (Phase 7 review — not fixed, need a decision)

| # | Finding | Impact | Suggested fix |
|---|---|---|---|
| O1 | Quota pre-check is read-then-record: concurrent requests all see the same month-to-date total | a user near the limit can overshoot it by (concurrent requests × estimate) | in-memory per-user reservation (valid with one worker, like the limiter); row lock on PostgreSQL |
| O2 | DOCX embedded images that fail to decode are still counted as OCR pages | billed credits for pages never OCR'd | count only images actually sent to the engine |
| O3 | PDF quota check runs after full native extraction | an over-quota user still costs up to 100 pages of native CPU per request (bounded by the rate limit) | split `plan()` (classification) from `execute()` as ARCHITECTURE §2 describes |
| O4 | Only `/v1/convert` is rate-limited; failed auth is unlimited (registration removed by the DPoP auth change) | `/v1/usage` aggregations can be hammered; failed DPoP checks cost ES256 CPU but no DB | apply the limiter to all token routes; per-IP limit (or proxy limit) on auth failures |
| O5 | Failures before body parsing (413, bad base64/JSON/multipart) are not usage-recorded | incomplete diagnostics | record in the route's outer error path |

## 7. Residual risks / deployment notes (accepted, documented)

- **TLS, HSTS, security headers, request buffering limits** terminate at the reverse proxy
  (Caddy — `DEPLOY.md`); the app itself serves plain HTTP behind it.
- **In-memory rate limiter** resets on restart and is per-process; correct only with
  `--workers 1` (stated in code + README); Redis interface ready.
- **Best-effort usage recording**: a DB outage at record time loses one metering row
  (logged, never masks the response).
- ~~Pepper rotation invalidates all keys~~ — superseded by the e-actes DPoP auth change:
  no pepper exists; signing keys rotate at the issuer (JWKS, daily) and tokens live ≤ 5 min.
- **SQLite on local disk only** (WAL requires POSIX locks); Litestream/`.backup` for backups.
- **Paddle pin 3.2.2**: upgrade only after upstream oneDNN fix (PR #79916) + re-run the
  paddle gate; model revisions should be baked/snapshotted for deterministic output.
- **LGPL transitive deps** (python-bidi, crc32c): dynamic-import justification in README
  license table (D12).
- **OCR quality blind spots** (vector-path text, wrong ToUnicode maps, PP-OCRv3 fallback
  languages): documented; `pdf_mode=ocr` override; warnings surfaced per request.
