"""Convert endpoint integration tests: both transports, both Accept modes, error codes."""

from __future__ import annotations

import base64
import multiprocessing as mp
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.engines.fake import FakeSpec
from app.engines.pool import OcrWorkerPool, PoolConfig
from app.main import create_app
from app.services.conversion_service import ConversionService
from tests.fixtures.docx_builders import build_runs, png_bytes
from tests.fixtures.pdf_builders import (
    build_pdf_encrypted,
    build_pdf_headings,
    build_pdf_scanned,
)


def convert_multipart(
    client: TestClient, headers: dict[str, str], data: bytes, name: str, options: str | None = None
) -> Any:
    files = {"file": (name, data, "application/octet-stream")}
    form = {"options": options} if options is not None else {}
    return client.post("/v1/convert", headers=headers, files=files, data=form)


def convert_json(
    client: TestClient, headers: dict[str, str], data: bytes, name: str, options: dict | None = None
) -> Any:
    payload: dict[str, Any] = {
        "file": {"content": base64.b64encode(data).decode(), "filename": name}
    }
    if options is not None:
        payload["options"] = options
    return client.post("/v1/convert", headers=headers, json=payload)


def test_multipart_docx(client: TestClient, auth_headers: dict[str, str]) -> None:
    response = convert_multipart(client, auth_headers, build_runs(), "runs.docx")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "completed"
    assert body["id"].startswith("conv_")
    assert body["document"]["format"] == "docx"
    assert "**gras**" in body["markdown"]
    assert body["usage"]["ocr_pages"] == 0
    assert body["usage"]["native_pages"] >= 1
    assert body["usage"]["credits"] >= 1
    assert body["pages"] == []


def test_json_base64_same_result(client: TestClient, auth_headers: dict[str, str]) -> None:
    data = build_runs()
    a = convert_multipart(client, auth_headers, data, "runs.docx").json()["markdown"]
    b = convert_json(client, auth_headers, data, "runs.docx").json()["markdown"]
    assert a == b


def test_accept_markdown(client: TestClient, auth_headers: dict[str, str]) -> None:
    response = convert_multipart(
        client, {**auth_headers, "Accept": "text/markdown"}, build_runs(), "runs.docx"
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/markdown")
    assert "**gras**" in response.text
    assert response.headers["X-Credits"].isdigit()
    assert response.headers["X-Pages-Native"].isdigit()
    assert response.headers["X-Pages-OCR"] == "0"
    assert response.headers["X-Processing-Time-Ms"].isdigit()
    assert response.headers["X-Request-ID"]


def test_format_md_query(client: TestClient, auth_headers: dict[str, str]) -> None:
    response = client.post(
        "/v1/convert?format=md",
        headers=auth_headers,
        files={"file": ("runs.docx", build_runs(), "application/octet-stream")},
    )
    assert response.headers["content-type"].startswith("text/markdown")


def test_options_multipart(client: TestClient, auth_headers: dict[str, str]) -> None:
    response = convert_multipart(
        client, auth_headers, build_runs(), "runs.docx", options='{"page_markers": true}'
    )
    assert response.status_code == 200


def test_pdf_native(client: TestClient, auth_headers: dict[str, str]) -> None:
    response = convert_json(client, auth_headers, build_pdf_headings(), "h.pdf")
    assert response.status_code == 200
    body = response.json()
    assert "# Rapport financier" in body["markdown"]
    assert body["pages"][0]["method"] == "text"
    assert body["usage"]["ocr_pages"] == 0


@pytest.mark.fake_ocr
def test_pdf_scanned_fake_ocr(client: TestClient, auth_headers: dict[str, str]) -> None:
    response = convert_json(client, auth_headers, build_pdf_scanned(), "scan.pdf")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["usage"]["ocr_pages"] == 1
    assert "simulé" in body["markdown"]
    assert body["pages"][0]["method"] == "ocr"
    assert body["pages"][0]["mean_confidence"] == 0.99
    assert body["document"]["language"] == "fr"


@pytest.mark.fake_ocr
def test_image_input(client: TestClient, auth_headers: dict[str, str]) -> None:
    response = convert_multipart(client, auth_headers, png_bytes((9, 9, 9)), "photo.png")
    assert response.status_code == 200
    assert response.json()["document"]["format"] == "image"


def test_unsupported_format(client: TestClient, auth_headers: dict[str, str]) -> None:
    response = convert_multipart(client, auth_headers, b"plain text, not a document", "note.txt")
    assert response.status_code == 415
    assert response.json()["error"]["code"] == "UNSUPPORTED_FORMAT"


def test_corrupt_docx(client: TestClient, auth_headers: dict[str, str]) -> None:
    response = convert_multipart(client, auth_headers, b"PK\x03\x04garbage", "bad.docx")
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "INVALID_FILE"


def test_encrypted_pdf(client: TestClient, auth_headers: dict[str, str]) -> None:
    response = convert_json(client, auth_headers, build_pdf_encrypted("secret"), "enc.pdf")
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "PDF_ENCRYPTED"


def test_invalid_base64(client: TestClient, auth_headers: dict[str, str]) -> None:
    response = client.post(
        "/v1/convert", headers=auth_headers, json={"file": {"content": "not base64!!"}}
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "INVALID_BASE64"


def test_data_uri_rejected(client: TestClient, auth_headers: dict[str, str]) -> None:
    content = "data:application/pdf;base64," + base64.b64encode(b"%PDF-1.4").decode()
    response = client.post("/v1/convert", headers=auth_headers, json={"file": {"content": content}})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "INVALID_BASE64"
    assert "data:" in response.json()["error"]["message"]


def test_invalid_json_body(client: TestClient, auth_headers: dict[str, str]) -> None:
    response = client.post(
        "/v1/convert",
        headers={**auth_headers, "Content-Type": "application/json"},
        content=b"{not json",
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "INVALID_REQUEST"


def test_wrong_content_type(client: TestClient, auth_headers: dict[str, str]) -> None:
    response = client.post(
        "/v1/convert", headers={**auth_headers, "Content-Type": "text/plain"}, content=b"x"
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "INVALID_REQUEST"


def test_unknown_option_field(client: TestClient, auth_headers: dict[str, str]) -> None:
    response = convert_json(client, auth_headers, build_runs(), "r.docx", options={"bogus": 1})
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "INVALID_OPTIONS"


def test_bad_options_json_string(client: TestClient, auth_headers: dict[str, str]) -> None:
    response = convert_multipart(client, auth_headers, build_runs(), "r.docx", options="{bad json")
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "INVALID_OPTIONS"


def test_unsupported_language(client: TestClient, auth_headers: dict[str, str]) -> None:
    response = convert_json(
        client, auth_headers, build_runs(), "r.docx", options={"language": "xx"}
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "UNSUPPORTED_LANGUAGE"


def test_disabled_submodule(client: TestClient, auth_headers: dict[str, str]) -> None:
    response = convert_json(
        client, auth_headers, build_runs(), "r.docx", options={"use_formula_recognition": True}
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "INVALID_OPTIONS"


def test_file_too_large_multipart(settings: Settings, migrated_client: Any) -> None:
    app = create_app(settings.model_copy(update={"max_upload_size_mb": 1}))
    with migrated_client(app) as client:
        reg = client.post("/v1/users", json={"email": "big@example.com"}).json()
        headers = {"Authorization": f"Bearer {reg['api_key']['key']}"}
        response = convert_multipart(client, headers, b"\0" * (2 * 1024 * 1024), "big.bin")
        assert response.status_code == 413
        assert response.json()["error"]["code"] == "FILE_TOO_LARGE"


def test_file_too_large_json(settings: Settings, migrated_client: Any) -> None:
    app = create_app(settings.model_copy(update={"max_upload_size_mb": 1}))
    with migrated_client(app) as client:
        reg = client.post("/v1/users", json={"email": "big@example.com"}).json()
        headers = {"Authorization": f"Bearer {reg['api_key']['key']}"}
        response = convert_json(client, headers, b"\0" * (2 * 1024 * 1024), "big.bin")
        assert response.status_code == 413
        assert response.json()["error"]["code"] == "FILE_TOO_LARGE"


def test_too_many_ocr_pages(settings: Settings, migrated_client: Any) -> None:
    app = create_app(settings.model_copy(update={"max_pages_ocr": 0}))
    with migrated_client(app) as client:
        reg = client.post("/v1/users", json={"email": "pages@example.com"}).json()
        headers = {"Authorization": f"Bearer {reg['api_key']['key']}"}
        response = convert_json(client, headers, build_pdf_scanned(), "scan.pdf")
        assert response.status_code == 413
        assert response.json()["error"]["code"] == "DOCUMENT_TOO_MANY_PAGES"


def test_ocr_disabled_server(settings: Settings, migrated_client: Any) -> None:
    app = create_app(settings.model_copy(update={"ocr_engine": "none"}))
    with migrated_client(app) as client:
        reg = client.post("/v1/users", json={"email": "native@example.com"}).json()
        headers = {"Authorization": f"Bearer {reg['api_key']['key']}"}
        native = convert_json(client, headers, build_pdf_headings(), "h.pdf")
        assert native.status_code == 200  # native path works without OCR
        scanned = convert_json(client, headers, build_pdf_scanned(), "scan.pdf")
        assert scanned.status_code == 422
        assert scanned.json()["error"]["code"] == "INVALID_OPTIONS"


def test_ocr_timeout_via_api(
    client: TestClient, auth_headers: dict[str, str], app: Any, settings: Settings
) -> None:
    counter = mp.get_context("spawn").Value("i", 0)
    pool = OcrWorkerPool(
        PoolConfig(
            kind="fake",
            fake_spec=FakeSpec(job_delay=5.0, delay_job=1, shared_counter=counter),
            job_timeout_seconds=0.5,
            startup_timeout_seconds=10.0,
        )
    )
    pool.start()
    original = app.state.conversion_service
    app.state.conversion_service = ConversionService(pool, settings)
    try:
        response = convert_json(client, auth_headers, build_pdf_scanned(), "scan.pdf")
        assert response.status_code == 504
        assert response.json()["error"]["code"] == "OCR_TIMEOUT"
        # worker respawned; the next request succeeds (delay only on job 1)
        again = convert_json(client, auth_headers, build_pdf_scanned(), "scan.pdf")
        assert again.status_code == 200
    finally:
        app.state.conversion_service = original
        pool.close()


def test_server_busy_via_api(
    client: TestClient, auth_headers: dict[str, str], app: Any, settings: Settings
) -> None:
    pool = OcrWorkerPool(
        PoolConfig(
            kind="fake",
            fake_spec=FakeSpec(),
            queue_max=1,
            queue_wait_seconds=0.3,
            startup_timeout_seconds=10.0,
        )
    )
    pool.start()
    original = app.state.conversion_service
    app.state.conversion_service = ConversionService(pool, settings)
    held = pool.acquire_lease(1)  # occupy the only worker
    try:
        response = convert_json(client, auth_headers, build_pdf_scanned(), "scan.pdf")
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "SERVER_BUSY"
        assert "Retry-After" in response.headers
    finally:
        held.release()
        app.state.conversion_service = original
        pool.close()


def test_convert_requires_auth(client: TestClient) -> None:
    response = client.post(
        "/v1/convert", files={"file": ("x.docx", b"x", "application/octet-stream")}
    )
    assert response.status_code == 401


# ---- review regressions (Phase 6)


def test_chunked_multipart_is_cut_at_the_limit(settings: Settings, migrated_client: Any) -> None:
    """No Content-Length: the server must stop pulling the body near the limit instead of
    spooling it all. Driven at the ASGI level (TestClient buffers whole bodies)."""
    app = create_app(settings.model_copy(update={"max_upload_size_mb": 1}))
    pulled = 0
    sent: list[dict[str, Any]] = []

    with migrated_client(app) as client:
        reg = client.post("/v1/users", json={"email": "stream@example.com"}).json()
        key = reg["api_key"]["key"]
        head = (
            b'--XX\r\nContent-Disposition: form-data; name="file"; filename="a.pdf"\r\n'
            b"Content-Type: application/pdf\r\n\r\n"
        )
        chunks = [head] + [b"0" * (1024 * 1024)] * 50 + [b"\r\n--XX--\r\n"]

        async def receive() -> dict[str, Any]:
            nonlocal pulled
            if not chunks:
                return {"type": "http.disconnect"}
            chunk = chunks.pop(0)
            pulled += len(chunk)
            return {"type": "http.request", "body": chunk, "more_body": bool(chunks)}

        async def send(message: dict[str, Any]) -> None:
            sent.append(message)

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/v1/convert",
            "raw_path": b"/v1/convert",
            "query_string": b"",
            "root_path": "",
            "headers": [
                (b"host", b"testserver"),
                (b"authorization", f"Bearer {key}".encode()),
                (b"content-type", b"multipart/form-data; boundary=XX"),
                (b"transfer-encoding", b"chunked"),
            ],
            "client": ("testclient", 1),
            "server": ("testserver", 80),
            "app": app,
            "state": {},
        }
        assert client.portal is not None
        client.portal.call(app, scope, receive, send)

    start = next(m for m in sent if m["type"] == "http.response.start")
    assert start["status"] == 413
    assert pulled <= 3 * 1024 * 1024  # stopped right after the 1 MB (+1 MB slack) limit


def test_malformed_multipart_is_422(client: TestClient, auth_headers: dict[str, str]) -> None:
    response = client.post(
        "/v1/convert",
        content=b'--XX\r\nContent-Disposition: form-data; name="file"\r\n',
        headers={**auth_headers, "Content-Type": "multipart/form-data"},  # no boundary
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "INVALID_REQUEST"


@pytest.mark.parametrize(
    ("accept", "markdown"),
    [
        ("text/markdown", True),
        ("application/json, text/markdown;q=0.1", False),
        ("text/markdown, application/json;q=0.5", True),
        ("text/markdown;q=0", False),
        ("*/*", False),
        ("text/markdown, */*;q=0.8", True),
        ("", False),
    ],
)
def test_accept_negotiation(
    client: TestClient, auth_headers: dict[str, str], accept: str, markdown: bool
) -> None:
    response = client.post(
        "/v1/convert",
        headers={**auth_headers, "Accept": accept},
        files={"file": ("r.docx", build_runs(), "application/octet-stream")},
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith(
        "text/markdown" if markdown else "application/json"
    )


def test_format_query_validated(client: TestClient, auth_headers: dict[str, str]) -> None:
    files = {"file": ("r.docx", build_runs(), "application/octet-stream")}
    as_json = client.post(
        "/v1/convert?format=json",
        headers={**auth_headers, "Accept": "text/markdown"},
        files=files,
    )
    assert as_json.headers["content-type"].startswith("application/json")
    bad = client.post("/v1/convert?format=xml", headers=auth_headers, files=files)
    assert bad.status_code == 422
    assert bad.json()["error"]["code"] == "INVALID_REQUEST"


def test_filename_and_language_bounded(client: TestClient, auth_headers: dict[str, str]) -> None:
    long_name = "dir/" + "a\x07" * 400 + ".docx"
    response = convert_multipart(client, auth_headers, build_runs(), long_name)
    filename = response.json()["document"]["filename"]
    assert len(filename) <= 255 and "\x07" not in filename
    too_long = convert_json(client, auth_headers, build_runs(), "r.docx", {"language": "x" * 40})
    assert too_long.status_code == 422
    assert too_long.json()["error"]["code"] == "INVALID_OPTIONS"


def test_ocr_waiters_do_not_block_native_conversions(settings: Settings) -> None:
    """With one native slot, a request waiting for an OCR worker must not hold it."""
    import threading

    from app.documents.ingest import ConvertOptions, InputDocument
    from app.engines.fake import FakeOcrEngine

    engine = FakeOcrEngine(queue_wait_seconds=5.0)
    service = ConversionService(engine, settings.model_copy(update={"native_max_concurrency": 1}))
    held = engine.acquire_lease(1)  # the only "worker" is busy
    ocr_done = threading.Event()

    def ocr_request() -> None:
        service.convert(InputDocument(png_bytes((1, 2, 3))), ConvertOptions())
        ocr_done.set()

    threading.Thread(target=ocr_request, daemon=True).start()
    try:
        result = service.convert(InputDocument(build_runs()), ConvertOptions())
        assert result.format == "docx" and not ocr_done.is_set()
    finally:
        held.release()
    assert ocr_done.wait(5.0)
