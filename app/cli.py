"""Admin CLI (PROMPT §5): user/key management + download-models.

Works regardless of REGISTRATION_ENABLED — this is how users are recovered and
onboarded when registration is disabled. Plaintext keys are printed exactly once.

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
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from app.core.config import Settings


@contextmanager
def _session() -> Iterator[Session]:
    from app.core.config import get_settings
    from app.db.session import create_db_engine, create_session_factory

    settings = get_settings()
    engine = create_db_engine(settings)
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            yield session
    finally:
        engine.dispose()


def _settings() -> Settings:
    from app.core.config import get_settings

    return get_settings()


def _create_user(email: str) -> int:
    from app.core.exceptions import AppError
    from app.services import user_service

    with _session() as session:
        try:
            user, _key, plaintext = user_service.create_user_with_first_key(
                session, email, _settings()
            )
        except AppError as exc:
            print(f"error: {exc.code}: {exc.message}", file=sys.stderr)
            return 1
        print(f"user created: {user.id} <{user.email}>")
        print(f"API key (shown once): {plaintext}")
    return 0


def _parse_expires(value: str | None) -> datetime | None:
    """ISO-8601 with an explicit offset; ValueError with a readable message otherwise."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"--expires is not ISO-8601: {value!r}") from exc
    if parsed.tzinfo is None:
        raise ValueError("--expires needs a timezone offset, e.g. 2027-01-01T00:00:00+00:00")
    return parsed


def _create_key(email: str, name: str, expires: str | None) -> int:
    from app.core.exceptions import AppError
    from app.db.repositories import user_repository
    from app.services import api_key_service

    try:
        expires_at = _parse_expires(expires)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    with _session() as session:
        user = user_repository.get_by_email(session, email.strip().lower())
        if user is None:
            print(f"error: no user with email {email}", file=sys.stderr)
            return 1
        try:
            key, plaintext = api_key_service.create_key(
                session, user.id, name, _settings(), expires_at
            )
        except AppError as exc:
            print(f"error: {exc.code}: {exc.message}", file=sys.stderr)
            return 1
        print(f"key created: {key.id} (prefix {key.key_prefix})")
        print(f"API key (shown once): {plaintext}")
    return 0


def _list_users() -> int:
    from app.db.repositories import user_repository

    with _session() as session:
        for user in user_repository.list_users(session):
            state = "active" if user.is_active else "inactive"
            print(f"{user.id}  {user.email:40s}  {state}  created {user.created_at.isoformat()}")
    return 0


def _set_user_active(email: str, active: bool) -> int:
    from app.db.repositories import user_repository

    with _session() as session:
        user = user_repository.get_by_email(session, email.strip().lower())
        if user is None:
            print(f"error: no user with email {email}", file=sys.stderr)
            return 1
        user_repository.set_active(session, user, active)
        session.commit()
        print(f"user {'activated' if active else 'deactivated'}: {user.id} <{user.email}>")
    return 0


def _revoke_key(key_id: str) -> int:
    from app.core.exceptions import AppError
    from app.db.models import ApiKey
    from app.services import api_key_service

    with _session() as session:
        key = session.get(ApiKey, key_id)
        if key is None:
            print(f"error: no key with id {key_id}", file=sys.stderr)
            return 1
        try:
            api_key_service.revoke_key(session, key.user_id, key_id)
        except AppError as exc:
            print(f"error: {exc.code}: {exc.message}", file=sys.stderr)
            return 1
        print(f"key revoked: {key_id}")
    return 0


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
    from app.core.config import get_settings
    from app.engines.paddle import languages as registry
    from app.engines.paddle.adapter import build_pipeline
    from app.engines.paddle.models import init_from_settings, write_manifest

    settings = get_settings()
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
    p = sub.add_parser("create-user", help="create a user + first API key (plaintext printed once)")
    p.add_argument("--email", required=True)
    p = sub.add_parser("create-key", help="create an additional API key for a user")
    p.add_argument("--email", required=True)
    p.add_argument("--name", default="cli")
    p.add_argument(
        "--expires", default=None, help="ISO-8601 expiry, e.g. 2027-01-01T00:00:00+00:00"
    )
    sub.add_parser("list-users", help="list users")
    p = sub.add_parser("backup-db", help="online-safe copy of the SQLite database")
    p.add_argument(
        "--output", default=None, help="target file (default: backup-<UTC>.db next to it)"
    )
    p = sub.add_parser("deactivate-user", help="deactivate a user by email")
    p.add_argument("--email", required=True)
    p = sub.add_parser("activate-user", help="re-activate a deactivated user by email")
    p.add_argument("--email", required=True)
    p = sub.add_parser("revoke-key", help="revoke a key by id (last-active-key rule applies)")
    p.add_argument("--key-id", required=True)
    args = parser.parse_args(argv)
    if args.command == "download-models":
        return _download_models()
    if args.command == "create-user":
        return _create_user(args.email)
    if args.command == "create-key":
        return _create_key(args.email, args.name, args.expires)
    if args.command == "list-users":
        return _list_users()
    if args.command == "backup-db":
        return _backup_db(args.output)
    if args.command == "deactivate-user":
        return _set_user_active(args.email, False)
    if args.command == "activate-user":
        return _set_user_active(args.email, True)
    if args.command == "revoke-key":
        return _revoke_key(args.key_id)
    return 2


if __name__ == "__main__":
    sys.exit(main())
