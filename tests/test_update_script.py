"""scripts/update.sh: the wait for the board after a restart.

The script is sourced, so only its functions are loaded: main() never runs,
and nothing is fetched, checked out or restarted. The "board" is a throwaway
HTTP server on a free port that starts after a delay."""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "update.sh"

pytestmark = pytest.mark.skipif(
    shutil.which("curl") is None or shutil.which("bash") is None,
    reason="needs bash + curl",
)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class _Projects(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200 if self.path == "/api/projects" else 404)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b"[]")

    def log_message(self, *args):
        pass


def _start_board_later(port: int, delay: float) -> list[ThreadingHTTPServer]:
    """Start a fake board on `port` after `delay` seconds, in the background."""
    started: list[ThreadingHTTPServer] = []

    def run():
        time.sleep(delay)
        srv = ThreadingHTTPServer(("127.0.0.1", port), _Projects)
        started.append(srv)
        srv.serve_forever()

    threading.Thread(target=run, daemon=True).start()
    return started


def _run(
    snippet: str, *args: str, env: dict | None = None
) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", "-c", f'source "{SCRIPT}"; {snippet}', "_", *args],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        env={**os.environ, **(env or {})},
    )


def test_board_that_starts_late_is_reported_up():
    port = _free_port()
    started = _start_board_later(port, 2.5)
    try:
        t0 = time.monotonic()
        r = _run('wait_for_board "$1" "$2"', str(port), "10")
        elapsed = time.monotonic() - t0
    finally:
        for srv in started:
            srv.shutdown()
    assert r.returncode == 0, r.stdout + r.stderr
    assert f"Board is up: http://localhost:{port}/" in r.stdout
    assert "Waiting for the board" in r.stdout
    assert r.stdout.count("Waiting for the board") == 1
    assert "curl" not in r.stdout + r.stderr
    assert "Failed to connect" not in r.stdout + r.stderr
    assert elapsed < 9


def test_board_that_never_answers_fails_after_the_wait():
    port = _free_port()
    t0 = time.monotonic()
    r = _run('wait_for_board "$1" "$2"', str(port), "2")
    elapsed = time.monotonic() - t0
    assert r.returncode == 1
    assert f"did not answer on port {port} within 2 s" in r.stdout
    assert "Logs:" in r.stdout and "stderr.log" in r.stdout
    assert "curl" not in r.stdout + r.stderr
    assert 1.5 <= elapsed < 8


def test_dots_show_progress_while_waiting():
    port = _free_port()
    r = _run('wait_for_board "$1" "$2"', str(port), "5")
    assert r.returncode == 1
    first_line = r.stdout.splitlines()[0]
    assert first_line.startswith("Waiting for the board")
    assert first_line.count(".") >= 2


@pytest.mark.parametrize(
    "value, expected", [(None, "60"), ("", "60"), ("90", "90"), ("5", "5")]
)
def test_update_wait_defaults_to_60_and_reads_the_env_var(value, expected):
    env = {} if value is None else {"KANBAN_UPDATE_WAIT": value}
    base = {k: v for k, v in os.environ.items() if k != "KANBAN_UPDATE_WAIT"}
    r = subprocess.run(
        ["bash", "-c", f'source "{SCRIPT}"; update_wait_seconds'],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
        env={**base, **env},
    )
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout.strip() == expected


@pytest.mark.parametrize("value", ["abc", "0", "-5", "1.5", "10s"])
def test_update_wait_rejects_values_that_are_not_whole_seconds(value):
    r = _run("update_wait_seconds", env={"KANBAN_UPDATE_WAIT": value})
    assert r.returncode != 0
    assert "KANBAN_UPDATE_WAIT" in r.stdout + r.stderr
