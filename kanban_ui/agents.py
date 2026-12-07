"""Who is running right now: kanban-main, the workers in their slots, the board's own jobs.

Read-only and subprocess-free: it reads the slot files the autopilot keeps, the store,
and the runner's in-memory state.
"""
from __future__ import annotations

import re
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from kanban_store.store import NEEDS_ME_STALE_SECONDS
from kanban_ui.autopilot import config, slots

_NEEDS_ME = ("question", "approval")
# a slot on a card in these columns is over even before anyone released it
_FINISHED = ("done", "uat", "cancelled")


# a "/" starts a path only at the start of the text or after whitespace, a quote, ( [ or =
_PATH = re.compile(r"(?<![^\s'\"(\[=])/[^\s'\"]+")


def _no_paths(text: Any) -> Any:
    """Absolute paths in tick text become their basename (this is exposed over MCP)."""
    if not isinstance(text, str):
        return text
    return _PATH.sub(lambda m: m.group(0).rstrip("/").rsplit("/", 1)[-1], text)


def _worktree(value: Any) -> str | None:
    name = Path(value).name if isinstance(value, str) and value else ""
    return name or None


def _slot_entries(project) -> dict[str, dict]:
    try:
        data = slots.load(slots.state_path(slots.slugify(project.name)))
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in data.items() if isinstance(v, dict)}


def _project_slots(project) -> dict[str, dict]:
    return {k: v for k, v in _slot_entries(project).items() if v.get("state") == "running"}


def all_slot_entries(projects, card_projects: dict[str, str]) -> list[tuple[str, str, dict]]:
    """[(project id, task id, entry)] for every slot entry, running or released, whose card is in
    that project (`card_projects`: task id -> project id)."""
    return [(p.id, tid, e) for p in projects for tid, e in _slot_entries(p).items()
            if card_projects.get(tid) == p.id]


def running_slots(store, projects=None, known: dict | None = None) -> dict[str, dict]:
    """Task id -> worker info for every running slot whose card exists in that project and is not finished.

    `known` (task id -> task) answers the card lookups without touching the store.
    """
    out: dict[str, dict] = {}
    for p in projects if projects is not None else store.list_projects():
        for tid, s in _project_slots(p).items():
            t = known.get(tid) if known is not None else store.get_task(tid, history_limit=0)
            if t is None or t.project_id != p.id or t.status in _FINISHED:
                continue
            out[tid] = {"project_id": p.id, "title": t.title, "label": s.get("label"), "branch": s.get("branch"),
                        "worktree": _worktree(s.get("worktree")), "started": s.get("started")}
    return out


_TICK_SLACK = timedelta(seconds=30)  # a tick stamps last_at after it read kanban-main


def _parse(ts: Any) -> datetime | None:
    if not isinstance(ts, str):
        return None
    try:
        d = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _fresh_state(enabled: bool, main: dict, tk: dict) -> Any:
    """kanban-main's state, unless it was not checked by the latest tick (or autopilot is off)."""
    if not enabled:
        return None
    at, last = _parse(main.get("at")), _parse(tk.get("last_at"))
    if at is not None and last is not None and at < last - _TICK_SLACK:
        return None
    return main.get("state")


def _main(autopilot: dict | None, store) -> dict:
    if autopilot is None:
        enabled = bool(store.get_settings().get("autopilot_enabled"))
        return {"label": config.LABEL, "enabled": enabled, "state": None, "state_at": None,
                "tick": {"last_at": None, "last_result": None, "last_error": None}}
    main = autopilot.get("main") or {}
    tk = autopilot.get("tick") or {}
    enabled = bool(autopilot.get("enabled"))
    return {"label": config.LABEL, "enabled": enabled,
            "state": _fresh_state(enabled, main, tk), "state_at": main.get("at"),
            "tick": {"last_at": tk.get("last_at"), "last_result": _no_paths(tk.get("last_result")),
                     "last_error": _no_paths(tk.get("last_error"))}}


def _jobs(store, commands: dict) -> list[dict]:
    rows: list[tuple[str, str, str | None, int | None]] = []
    for r in commands.get("running", []):
        rows.append((r["task_id"], r["rule"], r.get("started_at"), None))
    seen: dict[str, int] = {}
    for q in commands.get("queued", []):
        seen[q["rule"]] = seen.get(q["rule"], 0) + 1
        rows.append((q["task_id"], q["rule"], None, seen[q["rule"]]))
    n_running = len(commands.get("running", []))
    jobs = []
    for i, (tid, rule, started_at, pos) in enumerate(rows):
        t = store.get_task(tid, history_limit=0)
        jobs.append({"project_id": t.project_id if t else None, "task_id": tid,
                     "title": t.title if t else None, "rule": rule,
                     "status": "running" if i < n_running else "queued",
                     "started_at": started_at, "position": pos})
    return jobs


def _needs_me(w: dict) -> bool:
    return (w["agent"] or {}).get("state") in _NEEDS_ME and not w["stale"]


def overview(store, *, autopilot: dict | None, commands: dict) -> dict:
    projects = store.list_projects()
    names = {p.id: p.name for p in projects}
    infos = running_slots(store, projects)
    agents = store.agent_statuses(list(infos))
    cutoff = (datetime.now(timezone.utc) - timedelta(seconds=NEEDS_ME_STALE_SECONDS)).isoformat(timespec="seconds")
    workers = []
    for tid, w in infos.items():
        a = agents.get(tid)
        workers.append({"project_id": w["project_id"], "project_name": names.get(w["project_id"]),
                        "task_id": tid, "title": w["title"], "label": w["label"],
                        "branch": w["branch"], "worktree": w["worktree"], "started": w["started"],
                        "agent": asdict(a) if a else None,
                        "stale": bool(a) and a.updated_at < cutoff})
    workers.sort(key=lambda w: (0 if _needs_me(w) else 1, str(w["started"] or "")))
    jobs = _jobs(store, commands)
    by_project: dict[str, int] = {}
    for w in workers:
        by_project[w["project_id"]] = by_project.get(w["project_id"], 0) + 1
    return {
        "main": _main(autopilot, store),
        "workers": workers,
        "jobs": jobs,
        "counts": {"workers": len(workers),
                   "workers_by_project": by_project,
                   "jobs_running": sum(j["status"] == "running" for j in jobs),
                   "jobs_queued": sum(j["status"] == "queued" for j in jobs),
                   "needs_me": sum(_needs_me(w) for w in workers)},
    }
