"""SIGTERM graceful shutdown (PROMPT §3.4/§12 Phase 8).

Starts a real uvicorn server (OCR off), waits for readiness, sends SIGTERM and
asserts a clean exit within the grace period. The pool's own shutdown path is
covered by the fake-pool tests; this verifies the process-level contract.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def server(tmp_path: Path):
    env = {
        **os.environ,
        "DATABASE_URL": f"sqlite:///{tmp_path}/sigterm.db",
        "OCR_ENGINE": "none",
        "APP_ENV": "development",
        "API_KEY_PEPPER": "sigterm-pepper-0123456789abcdef",
        "LOG_FORMAT": "text",
        "APP_PORT": "8021",
    }
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:create_app",
            "--factory",
            "--host",
            "127.0.0.1",
            "--port",
            "8021",
            "--workers",
            "1",
            "--timeout-graceful-shutdown",
            "10",
        ],
        cwd=ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    deadline = time.monotonic() + 30.0
    ready = False
    while time.monotonic() < deadline:
        try:
            if httpx.get("http://127.0.0.1:8021/healthz", timeout=1.0).status_code == 200:
                ready = True
                break
        except httpx.HTTPError:
            time.sleep(0.2)
    if not ready:
        proc.kill()
        pytest.fail("server did not become ready")
    yield proc
    if proc.poll() is None:
        proc.kill()
        proc.wait(timeout=5)


def test_sigterm_clean_exit(server: subprocess.Popen[str]) -> None:
    server.send_signal(signal.SIGTERM)
    try:
        exit_code = server.wait(timeout=15)
    except subprocess.TimeoutExpired:
        server.kill()
        pytest.fail("server did not exit within the grace period after SIGTERM")
    output = server.stdout.read() if server.stdout else ""
    # uvicorn >= 0.29 finishes the graceful shutdown, then re-raises the captured signal so
    # the exit status tells the supervisor why it stopped: -SIGTERM is the clean outcome.
    assert exit_code in (0, -signal.SIGTERM), f"unclean exit: {exit_code}\n{output}"
    assert "Application shutdown complete" in output, output  # lifespan ran to the end
    assert "shutdown_complete" in output, output  # our lifespan teardown (pool, DB) ran
