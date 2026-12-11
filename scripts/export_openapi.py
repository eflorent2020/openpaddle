"""Export the OpenAPI spec to openapi.json (committed; a test fails on drift).

Uses explicit settings so the spec never depends on a local .env.
Run: .venv/bin/python scripts/export_openapi.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.core.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402


def build_spec() -> dict:
    settings = Settings(
        _env_file=None,
        app_env="development",
        api_key_pepper="export-pepper-0123456789abcdef",
        ocr_engine="none",
        database_url="sqlite:///./data/openapi-export.db",
    )
    app = create_app(settings)
    return dict(app.openapi())


def main() -> int:
    spec = build_spec()
    out = ROOT / "openapi.json"
    out.write_text(json.dumps(spec, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"wrote {out} ({len(spec['paths'])} paths)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
