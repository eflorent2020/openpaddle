"""Admin CLI user/key commands (Phase 6)."""

from __future__ import annotations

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
        api_key_pepper="cli-pepper-0123456789abcdef0123456789",
        ocr_engine="none",
    )
    monkeypatch.setattr(config, "get_settings", lambda: settings)
    import shutil

    shutil.copyfile(migrated_db_template, tmp_path / "cli.db")
    return settings


def test_user_key_lifecycle(cli_settings: Settings, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["create-user", "--email", "Admin@Example.com"]) == 0
    out = capsys.readouterr().out
    assert "admin@example.com" in out
    plaintext = next(line.split(": ", 1)[1] for line in out.splitlines() if "shown once" in line)
    assert plaintext.startswith("ocr_")

    assert cli.main(["create-key", "--email", "admin@example.com", "--name", "extra"]) == 0
    assert "key created" in capsys.readouterr().out

    assert cli.main(["list-users"]) == 0
    assert "admin@example.com" in capsys.readouterr().out

    assert cli.main(["deactivate-user", "--email", "admin@example.com"]) == 0
    assert "deactivated" in capsys.readouterr().out

    assert cli.main(["create-user", "--email", "admin@example.com"]) == 1  # duplicate


def test_revoke_key_rule(cli_settings: Settings, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["create-user", "--email", "solo@example.com"]) == 0
    capsys.readouterr()  # drain
    # only one active key -> revoke must fail with the last-active-key rule
    from sqlalchemy import select

    from app.db.models import ApiKey
    from app.db.session import create_db_engine, create_session_factory

    engine = create_db_engine(cli_settings)
    with create_session_factory(engine)() as session:
        key = session.scalar(select(ApiKey))
        assert key is not None
        key_id = key.id
    engine.dispose()
    assert cli.main(["revoke-key", "--key-id", key_id]) == 1
    assert "LAST_ACTIVE_KEY" in capsys.readouterr().err


def test_create_key_rejects_bad_expiry(
    cli_settings: Settings, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["create-user", "--email", "e@example.com"]) == 0
    for value in ("tomorrow", "2099-01-01T00:00:00", "2000-01-01T00:00:00+00:00"):
        assert cli.main(["create-key", "--email", "e@example.com", "--expires", value]) == 1
        assert "error:" in capsys.readouterr().err  # message, not a traceback


def test_deactivate_then_activate_user(
    cli_settings: Settings, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["create-user", "--email", "u@example.com"]) == 0
    assert cli.main(["deactivate-user", "--email", "u@example.com"]) == 0
    assert cli.main(["create-key", "--email", "u@example.com"]) == 1  # inactive user
    assert "USER_INACTIVE" in capsys.readouterr().err
    assert cli.main(["activate-user", "--email", "u@example.com"]) == 0
    assert cli.main(["create-key", "--email", "u@example.com"]) == 0


def test_backup_db(
    cli_settings: Settings, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import sqlite3

    assert cli.main(["create-user", "--email", "b@example.com"]) == 0
    target = tmp_path / "copy.db"
    assert cli.main(["backup-db", "--output", str(target)]) == 0
    with sqlite3.connect(target) as conn:
        emails = [row[0] for row in conn.execute("SELECT email FROM users")]
    assert emails == ["b@example.com"]
    assert cli.main(["backup-db", "--output", str(target)]) == 1  # never overwrites
    assert "already exists" in capsys.readouterr().err
