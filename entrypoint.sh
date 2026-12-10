#!/bin/sh
# Container entrypoint: config preflight, migrations before serving (PROMPT §9), then exec
# uvicorn (1 worker).
set -e

# Fail fast with a readable message (instead of an Alembic traceback in a restart loop)
# when the configuration is invalid or the data directory is not writable.
echo "entrypoint: checking configuration"
if ! python - <<'EOF'
import os
import sys
from pathlib import Path

from pydantic import ValidationError
from sqlalchemy.engine import make_url

from app.core.config import get_settings

try:
    settings = get_settings()
except ValidationError as exc:
    print("entrypoint: invalid configuration:", file=sys.stderr)
    for err in exc.errors():
        loc = ".".join(str(part) for part in err["loc"]) or "settings"
        print(f"  - {loc}: {err['msg']}", file=sys.stderr)
    print(
        "entrypoint: hint: copy .env.example to .env and set API_KEY_PEPPER "
        '(e.g. python -c "import secrets; print(secrets.token_urlsafe(48))").',
        file=sys.stderr,
    )
    sys.exit(1)

url = make_url(settings.database_url)
if url.get_backend_name() == "sqlite" and url.database not in (None, "", ":memory:"):
    directory = Path(url.database).parent
    probe = directory / ".write-test"
    try:
        directory.mkdir(parents=True, exist_ok=True)
        probe.touch()
        probe.unlink()
    except OSError:
        print(
            f"entrypoint: database directory {directory} is not writable by uid "
            f"{os.getuid()} (bind-mounted host directory owned by root?)",
            file=sys.stderr,
        )
        sys.exit(1)
EOF
then
    exit 1
fi

echo "entrypoint: applying database migrations"
alembic upgrade head

# Phase 5+: optional model pre-download into OCR_MODEL_DIR, e.g.
#   python -m app.cli download-models
# (models live on the models volume; not baked into the image by default)

echo "entrypoint: starting uvicorn"
exec uvicorn app.main:create_app --factory \
    --host "${APP_HOST:-0.0.0.0}" \
    --port "${APP_PORT:-8000}" \
    --workers 1 \
    --timeout-graceful-shutdown 30
