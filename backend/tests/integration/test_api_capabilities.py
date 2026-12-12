"""Capabilities + OpenAPI contract tests (Phase 6)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.fake_ocr
def test_capabilities(client: TestClient) -> None:
    response = client.get("/v1/capabilities")  # no auth
    assert response.status_code == 200
    body = response.json()
    assert body["formats"] == ["docx", *LEGACY, "pdf", "image"]
    assert "tiff" in body["image_formats"]
    fr = next(lang for lang in body["languages"] if lang["code"] == "fr")
    assert fr["rec_model"] == "latin_PP-OCRv5_mobile_rec"
    assert fr["shared_group"] == "latin"
    assert body["default_language"] == "fr"
    assert body["limits"]["max_upload_size_mb"] == 25
    assert body["ocr"]["tables"] is True
    assert body["ocr"]["formula"] is False


# .docm always (macros stripped in Python); .doc/.odt only where LibreOffice is installed
# (the image; not every dev/CI host)
LEGACY = ["docm", *(["doc", "odt"] if shutil.which("soffice") else [])]


def test_openapi_operation_ids(client: TestClient) -> None:
    spec = client.app.openapi()
    expected = {
        ("/v1/users", "post"): "registerUser",
        ("/v1/me", "get"): "getCurrentUser",
        ("/v1/keys", "get"): "listKeys",
        ("/v1/keys", "post"): "createKey",
        ("/v1/keys/{key_id}", "delete"): "revokeKey",
        ("/v1/convert", "post"): "convertDocument",
        ("/v1/capabilities", "get"): "getCapabilities",
        ("/healthz", "get"): "healthz",
        ("/readyz", "get"): "readyz",
    }
    for (path, method), operation_id in expected.items():
        assert spec["paths"][path][method]["operationId"] == operation_id


def test_openapi_error_responses_declared(client: TestClient) -> None:
    spec = client.app.openapi()
    convert = spec["paths"]["/v1/convert"]["post"]
    for status in ("401", "400", "413", "415", "422", "503", "504", "500"):
        assert status in convert["responses"], status
    assert "text/markdown" in convert["responses"]["200"]["content"]
    assert "multipart/form-data" in convert["requestBody"]["content"]
    assert "application/json" in convert["requestBody"]["content"]


def test_openapi_drift() -> None:
    from scripts.export_openapi import build_spec

    committed = json.loads((ROOT / "openapi.json").read_text(encoding="utf-8"))
    assert build_spec() == committed, "openapi.json drifted; run: python scripts/export_openapi.py"


def test_capabilities_without_ocr(client: TestClient) -> None:
    body = client.get("/v1/capabilities").json()  # test default: OCR_ENGINE=none
    assert body["ocr"]["available"] is False
    assert body["languages"] == [] and body["image_formats"] == []
    assert body["formats"] == ["docx", *LEGACY, "pdf"]


def test_openapi_has_no_framework_validation_schema(client: TestClient) -> None:
    spec = json.dumps(client.app.openapi())
    assert "HTTPValidationError" not in spec  # every 422 documents the error envelope
