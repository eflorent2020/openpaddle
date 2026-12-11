"""Admin CLI. Phase 5: download-models. User/key commands land in Phase 6.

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
    args = parser.parse_args(argv)
    if args.command == "download-models":
        return _download_models()
    return 2


if __name__ == "__main__":
    sys.exit(main())
