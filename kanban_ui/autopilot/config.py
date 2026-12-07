"""Autopilot settings: paths, binaries and caps, read from the environment at call time."""
from __future__ import annotations

import os
from pathlib import Path

LABEL = "kanban-main"
FALLBACK_TOTAL = 4
FALLBACK_PER_PROJECT = 2
FRESH_EVERY = 6


def root() -> Path:
    env = os.environ.get("KANBAN_AUTOPILOT_ROOT")
    if env:
        return Path(env)
    import kanban_ui

    return Path(kanban_ui.__file__).resolve().parent.parent


def state_dir() -> Path:
    return root() / "kanban_data"


def se_bin() -> str:
    return os.path.expanduser(
        os.environ.get("KANBAN_SE_BIN") or "~/.super.engineering/bin/se")


def gh_user() -> str:
    return os.environ.get("KANBAN_GH_USER") or "Gekkotron"


def exclude_projects() -> set[str]:
    raw = os.environ.get("KANBAN_AUTOPILOT_EXCLUDE", "")
    return {p.strip() for p in raw.split(",") if p.strip()}


def fresh_every() -> int:
    """Ticks kanban-main's conversation gets before the tick starts a fresh one (0 = never)."""
    raw = os.environ.get("KANBAN_MAIN_FRESH_EVERY", "").strip()
    try:
        n = int(raw)
    except ValueError:
        return FRESH_EVERY
    return n if n >= 0 else FRESH_EVERY


def board_url() -> str:
    from kanban_ui.review import _board_url  # lazy: review imports from automation

    return _board_url()


def subprocess_env() -> dict[str, str]:
    env = dict(os.environ)
    env["PATH"] = f"{Path(se_bin()).parent}:/opt/homebrew/bin:/usr/bin:/bin"
    return env


def brief_path(name: str) -> Path:
    return Path(__file__).resolve().parent / "brief" / name
