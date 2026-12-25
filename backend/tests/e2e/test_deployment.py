"""End-to-end tests against a RUNNING deployment (opt-in: pytest -m e2e).

    OCR_E2E_URL=https://ocr.alex-app.fr OCR_E2E_EMAIL=e2e@e-actes.app OCR_E2E_PASSWORD=… \
        .venv/bin/pytest -m e2e -s tests/e2e

Auth is the real desktop flow (e-actes.app DESIGN.md §1): the suite signs in to the e-actes API
(OCR_E2E_API, default https://api.e-actes.app) with a dedicated account, approves a device
"e2e-ci" and revokes it at the end. The account needs role CUSTOMER or FREEBIE.

Real HTTP, real models, the deployed image: every input family (DOCX, text PDF, columns PDF,
scanned PDF, degraded photo, multi-page TIFF, borderless table, hybrid PDF), both transports,
both response modes, and the main error paths. Assertions check content that must survive OCR
(stable words, page methods, order), not exact Markdown. Each conversion costs credits on the
e-actes account; failed requests are recorded at 0 credits.
"""

from __future__ import annotations

import base64
import json
import os
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from tests.e2e.eactes_auth import EactesDesktop

pytestmark = pytest.mark.e2e

ROOT = Path(__file__).resolve().parents[2]
ASSETS = Path(__file__).resolve().parent / "assets"
REAL = ROOT / "tests" / "fixtures" / "real"
URL = os.environ.get("OCR_E2E_URL", "").strip().rstrip("/")
API = os.environ.get("OCR_E2E_API", "").strip().rstrip("/") or "https://api.e-actes.app"
EMAIL = os.environ.get("OCR_E2E_EMAIL", "").strip()
PASSWORD = os.environ.get("OCR_E2E_PASSWORD", "").strip()
TIMINGS: list[tuple[str, float, str]] = []

if not URL or not EMAIL or not PASSWORD:
    pytest.skip(
        "set OCR_E2E_URL, OCR_E2E_EMAIL and OCR_E2E_PASSWORD to run the e2e suite",
        allow_module_level=True,
    )


@pytest.fixture(scope="module")
def http() -> Iterator[httpx.Client]:
    with httpx.Client(base_url=URL, timeout=httpx.Timeout(400.0, connect=15.0)) as client:
        yield client
    if TIMINGS:
        print(f"\n\n=== e2e timings against {URL}")
        for name, seconds, usage in TIMINGS:
            print(f"  {name:34s} {seconds:7.1f} s   {usage}")


@pytest.fixture(scope="module")
def desktop() -> Iterator[EactesDesktop]:
    client = EactesDesktop(API, URL, EMAIL, PASSWORD)
    client.login()
    yield client
    client.close()


def send(
    http: httpx.Client,
    desktop: EactesDesktop,
    method: str,
    path: str,
    **kwargs: Any,
) -> httpx.Response:
    """One OCR request with a fresh proof; on 401 refresh once and retry (DESIGN.md §1)."""
    extra: dict[str, str] = kwargs.pop("headers", None) or {}
    response = http.request(
        method, path, headers={**desktop.headers(method, path), **extra}, **kwargs
    )
    if response.status_code == 401:
        desktop.refresh()
        response = http.request(
            method, path, headers={**desktop.headers(method, path), **extra}, **kwargs
        )
    return response


def convert(
    http: httpx.Client,
    desktop: EactesDesktop,
    name: str,
    path: Path,
    options: dict[str, Any] | None = None,
    transport: str = "multipart",
) -> dict[str, Any]:
    started = time.monotonic()
    if transport == "multipart":
        files = {"file": (path.name, path.read_bytes(), "application/octet-stream")}
        data = {"options": json.dumps(options)} if options else None
        response = send(http, desktop, "POST", "/v1/convert", files=files, data=data)
    else:
        payload: dict[str, Any] = {
            "file": {"content": base64.b64encode(path.read_bytes()).decode(), "filename": path.name}
        }
        if options:
            payload["options"] = options
        response = send(http, desktop, "POST", "/v1/convert", json=payload)
    elapsed = time.monotonic() - started
    assert response.status_code == 200, f"{name}: {response.status_code} {response.text[:300]}"
    assert response.headers.get("x-request-id")
    body: dict[str, Any] = response.json()
    usage = body["usage"]
    TIMINGS.append(
        (
            name,
            elapsed,
            f"native={usage['native_pages']} ocr={usage['ocr_pages']} credits={usage['credits']} "
            f"server={usage['processing_time_ms'] / 1000:.1f}s",
        )
    )
    return body


def ocr_confidences(body: dict[str, Any]) -> list[float]:
    return [p["mean_confidence"] for p in body["pages"] if p["method"] == "ocr"]


# ---- service health and contract


def test_health_ready_capabilities(http: httpx.Client) -> None:
    assert http.get("/healthz").json() == {"status": "ok"}
    ready = http.get("/readyz")
    assert ready.status_code == 200, ready.text
    assert ready.json()["checks"] == {"database": "ok", "ocr_pool": "ok"}
    caps = http.get("/v1/capabilities").json()
    assert caps["ocr"]["available"] is True
    assert {"fr", "en"} <= {lang["code"] for lang in caps["languages"]}


def test_me(http: httpx.Client, desktop: EactesDesktop) -> None:
    me = send(http, desktop, "GET", "/v1/me")
    assert me.status_code == 200, me.text
    body = me.json()
    assert isinstance(body["sub"], str) and body["sub"]
    assert isinstance(body["sid"], str) and body["sid"]
    assert {"monthly_credit_limit", "credits_used_this_month", "credits_remaining"} <= set(
        body["quota"]
    )


# ---- native paths


def test_docx_multipart(http: httpx.Client, desktop: EactesDesktop) -> None:
    body = convert(
        http, desktop, "DOCX (LibreOffice), multipart", REAL / "rapport_libreoffice.docx"
    )
    md = body["markdown"]
    assert body["document"]["format"] == "docx" and body["usage"]["ocr_pages"] == 0
    assert md.startswith("# Rapport d'activité 2026")
    assert "**12,4 %**" in md and "[le rapport complet](https://example.com/rapport)" in md
    assert "- Marché européen en croissance" in md


def test_word_docx_with_table(http: httpx.Client, desktop: EactesDesktop) -> None:
    body = convert(http, desktop, "DOCX (Word, table props)", REAL / "word_tbl-props.docx")
    assert body["document"]["format"] == "docx"
    assert "|" in body["markdown"] or "<table>" in body["markdown"]


def test_text_pdf_base64_markdown_mode(http: httpx.Client, desktop: EactesDesktop) -> None:
    started = time.monotonic()
    path = REAL / "rapport_pdf_libreoffice.pdf"
    response = send(
        http,
        desktop,
        "POST",
        "/v1/convert",
        headers={"Accept": "text/markdown"},
        json={
            "file": {"content": base64.b64encode(path.read_bytes()).decode(), "filename": path.name}
        },
    )
    assert response.status_code == 200, response.text[:300]
    assert response.headers["content-type"].startswith("text/markdown")
    assert response.headers["x-pages-ocr"] == "0" and response.headers["x-pages-native"] == "2"
    md = response.text
    assert md.startswith("# Rapport annuel 2026")
    assert "M. Dupont a signé" in md  # a sentence, not a list item
    TIMINGS.append(("text PDF, base64 + text/markdown", time.monotonic() - started, "native=2"))


def test_two_column_pdf_reading_order(http: httpx.Client, desktop: EactesDesktop) -> None:
    body = convert(http, desktop, "two-column PDF", REAL / "colonnes_libreoffice.pdf")
    md = body["markdown"]
    assert body["usage"]["ocr_pages"] == 0 and body["pages"][0]["method"] == "text"
    # same output as the committed golden (tests/golden/expected/real_colonnes_libreoffice.md)
    golden = (ROOT / "tests/golden/expected/real_colonnes_libreoffice.md").read_text("utf-8")
    assert md == golden


# ---- OCR paths


def test_scanned_pdf(http: httpx.Client, desktop: EactesDesktop) -> None:
    body = convert(http, desktop, "scanned PDF (degraded FR)", ASSETS / "scan_fr_degraded.pdf")
    md = body["markdown"]
    assert body["usage"]["ocr_pages"] == 1 and body["usage"]["native_pages"] == 0
    assert body["document"]["language"] == "fr"
    assert "Rapport d'activité annuel" in md
    assert "progressé de 12,4" in md  # wrapped OCR lines re-joined with a space
    assert "1. Développer le réseau de partenaires en Europe." in md  # ordered list
    assert min(ocr_confidences(body)) > 0.85


def test_degraded_photo_jpeg(http: httpx.Client, desktop: EactesDesktop) -> None:
    body = convert(
        http, desktop, "degraded photo (JPEG)", ASSETS / "scan_fr_degraded.jpg", transport="json"
    )
    assert body["document"]["format"] == "image" and body["usage"]["ocr_pages"] == 1
    assert "Société Exemple" in body["markdown"]


def test_multipage_tiff(http: httpx.Client, desktop: EactesDesktop) -> None:
    body = convert(http, desktop, "multi-page TIFF (2 pages)", ASSETS / "multipage_fr_en.tiff")
    md = body["markdown"]
    assert body["usage"]["ocr_pages"] == 2 and [p["page_number"] for p in body["pages"]] == [1, 2]
    assert md.index("Rapport d'activité annuel") < md.index("Operations Dashboard")  # page order


def test_borderless_table_english(http: httpx.Client, desktop: EactesDesktop) -> None:
    body = convert(
        http,
        desktop,
        "borderless table (EN)",
        ASSETS / "borderless_table_en.png",
        {"language": "en"},
    )
    md = body["markdown"]
    assert body["document"]["language"] == "en"
    for cell in ("Rotterdam", "3,420", "97.2%", "Le Havre"):
        assert cell in md, cell


def test_hybrid_pdf_page_order(http: httpx.Client, desktop: EactesDesktop) -> None:
    body = convert(http, desktop, "hybrid PDF (text + scan)", ASSETS / "hybrid_text_scan.pdf")
    md = body["markdown"]
    assert [p["method"] for p in body["pages"]] == ["text", "ocr"]
    assert body["usage"] == {**body["usage"], "native_pages": 1, "ocr_pages": 1}
    assert md.index("Rapport hybride") < md.index("Northwind")


# ---- errors (recorded at 0 credits)


def test_error_paths(http: httpx.Client, desktop: EactesDesktop) -> None:
    unauth = http.post("/v1/convert", files={"file": ("x.pdf", b"%PDF-1.4", "application/pdf")})
    assert unauth.status_code == 401 and unauth.json()["error"]["code"] == "INVALID_TOKEN"
    garbage = http.get("/v1/me", headers={"Authorization": "DPoP garbage"})
    assert garbage.status_code == 401 and garbage.json()["error"]["code"] == "INVALID_TOKEN"
    gif = send(
        http,
        desktop,
        "POST",
        "/v1/convert",
        files={"file": ("a.gif", b"GIF89a" + b"\0" * 64, "image/gif")},
    )
    assert gif.status_code == 415 and gif.json()["error"]["code"] == "UNSUPPORTED_FORMAT"
    data_uri = send(
        http,
        desktop,
        "POST",
        "/v1/convert",
        json={"file": {"content": "data:application/pdf;base64,AAAA"}},
    )
    assert data_uri.status_code == 400 and data_uri.json()["error"]["code"] == "INVALID_BASE64"
    unknown = send(
        http,
        desktop,
        "POST",
        "/v1/convert",
        files={"file": ("r.docx", (REAL / "rapport_libreoffice.docx").read_bytes())},
        data={"options": '{"no_such_option": true}'},
    )
    assert unknown.status_code == 422 and unknown.json()["error"]["code"] == "INVALID_OPTIONS"
    for response in (unauth, gif, data_uri, unknown):
        assert response.json()["error"]["request_id"] == response.headers["x-request-id"]


def test_usage_records_the_run(http: httpx.Client, desktop: EactesDesktop) -> None:
    usage = send(http, desktop, "GET", "/v1/usage", params={"limit": 50}).json()
    statuses = {r["status"] for r in usage["recent_requests"]["items"]}
    assert {"completed", "failed"} <= statuses
    failed = [r for r in usage["recent_requests"]["items"] if r["status"] == "failed"]
    assert all(r["credits"] == 0 for r in failed)
