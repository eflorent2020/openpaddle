"""Admin CLI: download-models + backup-db.

Identity lives in e-actes.app (the identity provider, DESIGN.md): there are no local
users or API keys to manage here. Access is granted by the e-actes account's roles
(CUSTOMER or FREEBIE) and the `ocr:convert` scope of its desktop-app tokens.

download-models builds one pipeline per distinct model set needed by
OCR_PRELOAD_LANGUAGES + OCR_LANGUAGES (downloading missing models into OCR_MODEL_DIR),
then writes manifest.json so workers can verify and never download at runtime. The
language set comes from the server settings on purpose: the manifest fingerprint must
match what the workers will be asked for.
"""

from __future__ import annotations

import argparse
import gc
import os
import sys
from datetime import datetime
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.core.config import Settings


def _settings() -> Settings:
    from app.core.config import get_settings

    return get_settings()


def _backup_db(output: str | None) -> int:
    """Online-safe SQLite copy (sqlite3 backup API: consistent even while the API writes)."""
    import sqlite3
    from datetime import UTC
    from pathlib import Path

    from sqlalchemy.engine import make_url

    url = make_url(_settings().database_url)
    if url.get_backend_name() != "sqlite" or not url.database or url.database == ":memory:":
        print(
            "error: backup-db supports file-based SQLite only (use pg_dump for PostgreSQL)",
            file=sys.stderr,
        )
        return 1
    source_path = Path(url.database)
    if not source_path.is_file():
        print(f"error: database file not found: {source_path}", file=sys.stderr)
        return 1
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    target = Path(output) if output else source_path.with_name(f"backup-{stamp}.db")
    if target.exists():
        print(f"error: {target} already exists", file=sys.stderr)
        return 1
    source = sqlite3.connect(f"file:{source_path}?mode=ro", uri=True)
    try:
        dest = sqlite3.connect(target)
        try:
            source.backup(dest)
        finally:
            dest.close()
    finally:
        source.close()
    print(f"backup written: {target}")
    return 0


def _download_models() -> int:
    from app.engines.paddle import languages as registry
    from app.engines.paddle.adapter import build_pipeline
    from app.engines.paddle.models import init_from_settings, write_manifest

    settings = _settings()
    init = init_from_settings(settings)
    # same-filesystem temp dir: PaddleX downloads to a temp dir then shutil.move()s into
    # the cache; a cross-filesystem move copies file by file and an interrupted copy would
    # leave a partial model dir that later looks complete (paddle-notes §6.1)
    tmp = os.path.join(init.model_dir, ".tmp")
    os.makedirs(tmp, exist_ok=True)
    os.environ["TMPDIR"] = tmp
    built: set[tuple[str, str]] = set()
    for code in sorted(set(init.preload_languages) | set(init.languages)):
        key = registry.model_key(code)
        if key in built:
            continue
        paddle_code = registry.to_paddle(code)
        print(f"building pipeline for {code} ({paddle_code}: {key[0]} + {key[1]})...", flush=True)
        pipeline = build_pipeline(paddle_code, init)
        del pipeline
        gc.collect()
        built.add(key)
    path = write_manifest(init.model_dir, init)
    print(f"manifest written: {path}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="app.cli", description="Document-to-Markdown admin CLI")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser(
        "download-models",
        help="download the OCR models for OCR_PRELOAD_LANGUAGES + OCR_LANGUAGES and write "
        "the manifest",
    )
    p = sub.add_parser("backup-db", help="online-safe copy of the SQLite database")
    p.add_argument(
        "--output", default=None, help="target file (default: backup-<UTC>.db next to it)"
    )
    args = parser.parse_args(argv)
    if args.command == "download-models":
        return _download_models()
    if args.command == "backup-db":
        return _backup_db(args.output)
    return 2


if __name__ == "__main__":
    sys.exit(main())
