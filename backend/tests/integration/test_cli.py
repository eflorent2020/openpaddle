"""Admin CLI: backup-db (identity lives in e-actes.app — no local user/key commands)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

import app.cli as cli
import app.core.config as config
from app.core.config import Settings


@pytest.fixture
def cli_settings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, migrated_db_template: Path
) -> Settings:
    settings = Settings(
        _env_file=None,
        database_url=f"sqlite:///{tmp_path}/cli.db",
        ocr_engine="none",
    )
    monkeypatch.setattr(config, "get_settings", lambda: settings)
    import shutil

    shutil.copyfile(migrated_db_template, tmp_path / "cli.db")
    return settings


def test_backup_db(
    cli_settings: Settings, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with sqlite3.connect(tmp_path / "cli.db") as conn:
        conn.execute(
            "INSERT INTO usage_records (id, request_id, user_id, device_id, status, "
            "input_format, bytes_in, page_count, native_pages, ocr_pages, credits, "
            "processing_time_ms, created_at) VALUES "
            "('r1', 'q1', 'u1', 'd1', 'completed', 'pdf', 1, 1, 1, 0, 1, 1, '2026-12-21 00:00:00')"
        )
    target = tmp_path / "copy.db"
    assert cli.main(["backup-db", "--output", str(target)]) == 0
    with sqlite3.connect(target) as conn:
        rows = list(conn.execute("SELECT request_id, user_id, device_id FROM usage_records"))
    assert rows == [("q1", "u1", "d1")]
    assert cli.main(["backup-db", "--output", str(target)]) == 1  # never overwrites
    assert "already exists" in capsys.readouterr().err


def test_backup_db_refuses_non_sqlite(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    settings = Settings(_env_file=None, database_url="postgresql://u:p@h/db", ocr_engine="none")
    monkeypatch.setattr(config, "get_settings", lambda: settings)
    assert cli.main(["backup-db"]) == 1
    assert "SQLite only" in capsys.readouterr().err


def test_no_user_or_key_commands() -> None:
    for command in ("create-user", "create-key", "list-users", "revoke-key"):
        with pytest.raises(SystemExit) as exc:
            cli.main([command])
        assert exc.value.code == 2  # argparse: invalid choice
