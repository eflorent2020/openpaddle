"""Paddle worker process entry (ARCHITECTURE §6.2).

Before importing paddle: verify the model manifest (fail fast, never download).
Then cross-check the language registry, preload pipelines, report ready, and serve page
jobs: LRU pipeline -> predict -> adapter -> IR result over the pipe. Paddle objects never
leave this process. After a pipeline eviction the worker asks to be recycled (paddle does
not return native memory on eviction); the supervisor does it when the lease ends.
"""

from __future__ import annotations

import contextlib
import logging
import os
from multiprocessing.connection import Connection

from app.engines.base import OcrPageOptions
from app.engines.paddle.models import PaddleInitConfig, verify_manifest

logger = logging.getLogger(__name__)


def _configure_logging() -> None:
    """Spawned processes start with logging unconfigured: emit plain records on stderr
    (collected with the container logs) instead of Python's last-resort handler."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s ocr-worker[%(process)d] %(name)s: %(message)s",
    )


def _send_startup_error(conn: Connection, reason: str) -> None:
    with contextlib.suppress(OSError, BrokenPipeError):
        conn.send(("startup_error", reason))


def paddle_worker_main(conn: Connection, init: PaddleInitConfig | None) -> None:
    _configure_logging()
    if init is None:
        _send_startup_error(conn, "missing paddle init config")
        return
    ok, reason = verify_manifest(init.model_dir, init)
    if not ok:
        logger.error("ocr_worker_startup_error: %s", reason)
        _send_startup_error(conn, reason)
        return
    os.environ["PADDLE_PDX_CACHE_HOME"] = init.model_dir

    ready_sent = False
    try:
        from app.engines.paddle import languages
        from app.engines.paddle.adapter import (
            PipelineCache,
            adapt_page,
            predict_page,
            preprocessed_png,
            validate_options,
        )

        languages.verify_against_engine(sorted(set(init.preload_languages) | set(init.languages)))
        cache = PipelineCache(init)
        for language in init.preload_languages:
            cache.get(language)
        conn.send(("ready",))
        ready_sent = True
        while True:
            try:
                msg = conn.recv()
            except EOFError:
                return
            if msg[0] == "shutdown":
                return
            if msg[0] != "job":
                continue
            _, job_id, png, options = msg
            try:
                assert isinstance(options, OcrPageOptions)
                validate_options(options, init)
                evictions = cache.evictions
                pipeline = cache.get(options.language)
                if cache.evictions != evictions:
                    conn.send(("recycle",))
                res = predict_page(pipeline, png, options)
                result = adapt_page(
                    res,
                    preprocessed_png(res) or png,
                    page_number=options.page_number,
                    dpi=options.dpi,
                    formula_enabled=init.enable_formula,
                )
                conn.send(("result", job_id, result))
            except Exception as exc:
                from app.core.exceptions import AppError

                if isinstance(exc, AppError):
                    conn.send(("error", job_id, exc.code, exc.message))
                else:
                    logger.exception("ocr_job_failed")
                    conn.send(("error", job_id, "CONVERSION_FAILED", "OCR processing failed."))
    except Exception as exc:
        logger.exception("ocr_worker_startup_failed")
        if not ready_sent:
            _send_startup_error(conn, f"model load failed: {type(exc).__name__}")
