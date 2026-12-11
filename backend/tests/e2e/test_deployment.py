"""End-to-end tests against a RUNNING deployment (opt-in: pytest -m e2e).

    OCR_E2E_URL=https://ocr.e-actes.app OCR_E2E_KEY=ocr_… .venv/bin/pytest -m e2e -s tests/e2e

Real HTTP, real models, the deployed image: every input family (DOCX, text PDF, columns PDF,
scanned PDF, degraded photo, multi-page TIFF, borderless table, hybrid PDF), both transports,
both response modes, and the main error paths. Assertions check content that must survive OCR
(stable words, page methods, order), not exact Markdown. Each conversion costs credits on the
key's account; failed requests are recorded at 0 credits.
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

pytestmark = pytest.mark.e2e

ROOT = Path(__file__).resolve().parents[2]
ASSETS = Path(__file__).resolve().parent / "assets"
REAL = ROOT / "tests" / "fixtures" / "real"
URL = os.environ.get("OCR_E2E_URL", "").strip().rstrip("/")
KEY = os.environ.get("OCR_E2E_KEY", "").strip()
TIMINGS: list[tuple[str, float, str]] = []

if not URL or not KEY:
    pytest.skip("set OCR_E2E_URL and OCR_E2E_KEY to run the e2e suite", allow_module_level=True)


@pytest.fixture(scope="module")
def http() -> Iterator[httpx.Client]:
    with httpx.Client(base_url=URL, timeout=httpx.Timeout(400.0, connect=15.0)) as client:
        yield client
    if TIMINGS:
        print(f"\n\n=== e2e timings against {URL}")
        for name, seconds, usage in TIMINGS:
            print(f"  {name:34s} {seconds:7.1f} s   {usage}")


def auth(extra: dict[str, str] | None = None) -> dict[str, str]:
    return {"Authorization": f"Bearer {KEY}", **(extra or {})}


def convert(
    http: httpx.Client,
    name: str,
    path: Path,
    options: dict[str, Any] | None = None,
    transport: str = "multipart",
) -> dict[str, Any]:
    started = time.monotonic()
    if transport == "multipart":
        files = {"file": (path.name, path.read_bytes(), "application/octet-stream")}
        data = {"options": json.dumps(options)} if options else None
        response = http.post("/v1/convert", headers=auth(), files=files, data=data)
    else:
        payload: dict[str, Any] = {
            "file": {"content": base64.b64encode(path.read_bytes()).decode(), "filename": path.name}
        }
        if options:
            payload["options"] = options
        response = http.post("/v1/convert", headers=auth(), json=payload)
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


def test_me(http: httpx.Client) -> None:
    me = http.get("/v1/me", headers=auth())
    assert me.status_code == 200, me.text
    assert me.json()["key"]["is_active"] is True


# ---- native paths


def test_docx_multipart(http: httpx.Client) -> None:
    body = convert(http, "DOCX (LibreOffice), multipart", REAL / "rapport_libreoffice.docx")
    md = body["markdown"]
    assert body["document"]["format"] == "docx" and body["usage"]["ocr_pages"] == 0
    assert md.startswith("# Rapport d'activité 2026")
    assert "**12,4 %**" in md and "[le rapport complet](https://example.com/rapport)" in md
    assert "- Marché européen en croissance" in md


def test_word_docx_with_table(http: httpx.Client) -> None:
    body = convert(http, "DOCX (Word, table props)", REAL / "word_tbl-props.docx")
    assert body["document"]["format"] == "docx"
    assert "|" in body["markdown"] or "<table>" in body["markdown"]


def test_text_pdf_base64_markdown_mode(http: httpx.Client) -> None:
    started = time.monotonic()
    path = REAL / "rapport_pdf_libreoffice.pdf"
    response = http.post(
        "/v1/convert",
        headers=auth({"Accept": "text/markdown"}),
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


def test_two_column_pdf_reading_order(http: httpx.Client) -> None:
    body = convert(http, "two-column PDF", REAL / "colonnes_libreoffice.pdf")
    md = body["markdown"]
    assert body["usage"]["ocr_pages"] == 0 and body["pages"][0]["method"] == "text"
    # same output as the committed golden (tests/golden/expected/real_colonnes_libreoffice.md)
    golden = (ROOT / "tests/golden/expected/real_colonnes_libreoffice.md").read_text("utf-8")
    assert md == golden


# ---- OCR paths


def test_scanned_pdf(http: httpx.Client) -> None:
    body = convert(http, "scanned PDF (degraded FR)", ASSETS / "scan_fr_degraded.pdf")
    md = body["markdown"]
    assert body["usage"]["ocr_pages"] == 1 and body["usage"]["native_pages"] == 0
    assert body["document"]["language"] == "fr"
    assert "Rapport d'activité annuel" in md
    assert "progressé de 12,4" in md  # wrapped OCR lines re-joined with a space
    assert "1. Développer le réseau de partenaires en Europe." in md  # ordered list
    assert min(ocr_confidences(body)) > 0.85


def test_degraded_photo_jpeg(http: httpx.Client) -> None:
    body = convert(http, "degraded photo (JPEG)", ASSETS / "scan_fr_degraded.jpg", transport="json")
    assert body["document"]["format"] == "image" and body["usage"]["ocr_pages"] == 1
    assert "Société Exemple" in body["markdown"]


def test_multipage_tiff(http: httpx.Client) -> None:
    body = convert(http, "multi-page TIFF (2 pages)", ASSETS / "multipage_fr_en.tiff")
    md = body["markdown"]
    assert body["usage"]["ocr_pages"] == 2 and [p["page_number"] for p in body["pages"]] == [1, 2]
    assert md.index("Rapport d'activité annuel") < md.index("Operations Dashboard")  # page order


def test_borderless_table_english(http: httpx.Client) -> None:
    body = convert(
        http, "borderless table (EN)", ASSETS / "borderless_table_en.png", {"language": "en"}
    )
    md = body["markdown"]
    assert body["document"]["language"] == "en"
    for cell in ("Rotterdam", "3,420", "97.2%", "Le Havre"):
        assert cell in md, cell


def test_hybrid_pdf_page_order(http: httpx.Client) -> None:
    body = convert(http, "hybrid PDF (text + scan)", ASSETS / "hybrid_text_scan.pdf")
    md = body["markdown"]
    assert [p["method"] for p in body["pages"]] == ["text", "ocr"]
    assert body["usage"] == {**body["usage"], "native_pages": 1, "ocr_pages": 1}
    assert md.index("Rapport hybride") < md.index("Northwind")


# ---- errors (recorded at 0 credits)


def test_error_paths(http: httpx.Client) -> None:
    unauth = http.post("/v1/convert", files={"file": ("x.pdf", b"%PDF-1.4", "application/pdf")})
    assert unauth.status_code == 401 and unauth.json()["error"]["code"] == "API_KEY_MISSING"
    bad_key = http.get("/v1/me", headers={"Authorization": "Bearer ocr_00000000_nope"})
    assert bad_key.status_code == 401
    gif = http.post(
        "/v1/convert",
        headers=auth(),
        files={"file": ("a.gif", b"GIF89a" + b"\0" * 64, "image/gif")},
    )
    assert gif.status_code == 415 and gif.json()["error"]["code"] == "UNSUPPORTED_FORMAT"
    data_uri = http.post(
        "/v1/convert",
        headers=auth(),
        json={"file": {"content": "data:application/pdf;base64,AAAA"}},
    )
    assert data_uri.status_code == 400 and data_uri.json()["error"]["code"] == "INVALID_BASE64"
    unknown = http.post(
        "/v1/convert",
        headers=auth(),
        files={"file": ("r.docx", (REAL / "rapport_libreoffice.docx").read_bytes())},
        data={"options": '{"no_such_option": true}'},
    )
    assert unknown.status_code == 422 and unknown.json()["error"]["code"] == "INVALID_OPTIONS"
    for response in (unauth, gif, data_uri, unknown):
        assert response.json()["error"]["request_id"] == response.headers["x-request-id"]


def test_usage_records_the_run(http: httpx.Client) -> None:
    usage = http.get("/v1/usage", headers=auth(), params={"limit": 50}).json()
    statuses = {r["status"] for r in usage["recent_requests"]["items"]}
    assert {"completed", "failed"} <= statuses
    failed = [r for r in usage["recent_requests"]["items"] if r["status"] == "failed"]
    assert all(r["credits"] == 0 for r in failed)
