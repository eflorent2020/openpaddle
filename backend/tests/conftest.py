from __future__ import annotations

import shutil
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI

from app.core.config import Settings
from app.main import create_app
from tests.fixtures.dpop import ISSUER, RESOURCE, DpopTestClient, Issuer, JwksServer, login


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
def issuer() -> Issuer:
    return Issuer()


@pytest.fixture(scope="session")
def jwks_server(issuer: Issuer) -> Iterator[JwksServer]:
    with JwksServer(issuer) as server:
        yield server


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
def settings(tmp_path: Path, request: pytest.FixtureRequest, jwks_server: JwksServer) -> Settings:
    """OCR off by default (no worker process per test); `@pytest.mark.fake_ocr` runs the
    app with a real fake-worker pool."""
    fake_ocr = request.node.get_closest_marker("fake_ocr") is not None
    return Settings(
        _env_file=None,
        database_url=f"sqlite:///{tmp_path}/test.db",
        app_env="development",
        auth_issuer=ISSUER,
        auth_jwks_url=jwks_server.jwks_url,
        auth_resource=RESOURCE,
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
def migrated_client(migrated_db_template: Path) -> Callable[[FastAPI], DpopTestClient]:
    """TestClient for an app built in the test, on a freshly migrated database."""

    def make(app: FastAPI) -> DpopTestClient:
        _install_schema(app, migrated_db_template)
        return DpopTestClient(app)

    return make


@pytest.fixture
def client(app: FastAPI, migrated_db_template: Path) -> Iterator[DpopTestClient]:
    _install_schema(app, migrated_db_template)
    with DpopTestClient(app) as test_client:
        pool = getattr(app.state, "ocr_pool", None)
        if pool is not None:
            import time

            deadline = time.monotonic() + 10.0
            while pool.state() not in {"ok", "unhealthy"} and time.monotonic() < deadline:
                time.sleep(0.02)
        yield test_client


@pytest.fixture
def auth_headers(client: DpopTestClient, issuer: Issuer) -> dict[str, str]:
    """Authenticate the client as a fresh desktop identity. The dict stays empty: a
    DPoP proof is single-use (jti), so DpopTestClient mints one per request instead."""
    client.identity = login(issuer)
    return {}
