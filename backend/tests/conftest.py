from __future__ import annotations

import shutil
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--update-goldens",
        action="store_true",
        default=False,
        help="regenerate golden Markdown files on purpose (review the diff!)",
    )


@pytest.fixture
def update_goldens(request: pytest.FixtureRequest) -> bool:
    return bool(request.config.getoption("--update-goldens"))


PROJECT_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="session")
def migrated_db_template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """One `alembic upgrade head` per session; tests get a copy (the schema under test is
    the migrated one, never `create_all`)."""
    from alembic import command
    from alembic.config import Config

    path = tmp_path_factory.mktemp("db-template") / "template.db"
    cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(PROJECT_ROOT / "migrations"))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{path}")
    command.upgrade(cfg, "head")
    return path


@pytest.fixture
def settings(tmp_path: Path, request: pytest.FixtureRequest) -> Settings:
    """OCR off by default (no worker process per test); `@pytest.mark.fake_ocr` runs the
    app with a real fake-worker pool."""
    fake_ocr = request.node.get_closest_marker("fake_ocr") is not None
    return Settings(
        _env_file=None,
        database_url=f"sqlite:///{tmp_path}/test.db",
        app_env="development",
        api_key_pepper="test-pepper-0123456789abcdef0123456789abcdef",
        log_format="text",
        ocr_engine="fake" if fake_ocr else "none",
    )


@pytest.fixture
def app(settings: Settings) -> FastAPI:
    return create_app(settings)


def _install_schema(app: FastAPI, template: Path) -> None:
    from sqlalchemy.engine import make_url

    database = make_url(app.state.settings.database_url).database
    assert database is not None
    shutil.copyfile(template, database)


@pytest.fixture
def migrated_client(migrated_db_template: Path) -> Callable[[FastAPI], TestClient]:
    """TestClient for an app built in the test, on a freshly migrated database."""

    def make(app: FastAPI) -> TestClient:
        _install_schema(app, migrated_db_template)
        return TestClient(app)

    return make


@pytest.fixture
def client(app: FastAPI, migrated_db_template: Path) -> Iterator[TestClient]:
    _install_schema(app, migrated_db_template)
    with TestClient(app) as test_client:
        pool = getattr(app.state, "ocr_pool", None)
        if pool is not None:
            import time

            deadline = time.monotonic() + 10.0
            while pool.state() not in {"ok", "unhealthy"} and time.monotonic() < deadline:
                time.sleep(0.02)
        yield test_client


@pytest.fixture
def registration(client: TestClient) -> dict[str, Any]:
    response = client.post("/v1/users", json={"email": "dev@example.com"})
    assert response.status_code == 201, response.text
    return dict(response.json())


@pytest.fixture
def api_key(registration: dict[str, Any]) -> str:
    return str(registration["api_key"]["key"])


@pytest.fixture
def auth_headers(api_key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {api_key}"}
