"""Shared fixtures.

``kanban_ui.main`` opens its store at import time, so the environment is
pointed at a throw-away directory before any test module imports it — the
suite never touches the repo's own ``tasks.db`` or ``kanban_data/``.
"""
from __future__ import annotations

import os
import tempfile
import time
from pathlib import Path

import pytest

_TMP = Path(tempfile.mkdtemp(prefix="agent-kanban-tests-"))
os.environ["KANBAN_DB"] = str(_TMP / "api.db")
os.environ["KANBAN_RULES_FILE"] = str(_TMP / "rules.json")
os.environ["KANBAN_WEBHOOKS_FILE"] = str(_TMP / "webhooks.json")
os.environ["KANBAN_INBOX_DIR"] = str(_TMP / "inbox")
os.environ["KANBAN_LOG_DIR"] = str(_TMP / "logs")
os.environ["KANBAN_EVENTS_INTERVAL"] = "0.05"
os.environ.pop("KANBAN_ACTOR", None)
os.environ.pop("KANBAN_PROJECT_ID", None)
os.environ.pop("KANBAN_REVIEW_MAX_CONCURRENT", None)
os.environ["KANBAN_AUTOPILOT_ROOT"] = str(_TMP / "root")
os.environ["KANBAN_SE_BIN"] = str(_TMP / "no-such-se")
os.environ["KANBAN_PORT"] = "1"
os.environ.pop("KANBAN_AUTOPILOT_EXCLUDE", None)

from kanban_store import Store  # noqa: E402


@pytest.fixture
def store(tmp_path: Path) -> Store:
    s = Store(tmp_path / "tasks.db")
    s.create_project("proj", "Proj")
    yield s
    s.close()


def wait_until(pred, timeout: float = 5.0, step: float = 0.02) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(step)
    return pred()


@pytest.fixture(scope="session", autouse=True)
def _no_real_github_ci():
    """The board's minute sweep asks GitHub for the CI of Testing cards in
    Auto-merge projects. Tests never reach GitHub: the client cannot be made,
    so CI reads as "none" (fail closed) unless a test installs its own fake."""
    from kanban_ui import review

    def no_github():
        raise RuntimeError("no GitHub in tests")

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(review, "_github_client", no_github)
        yield
