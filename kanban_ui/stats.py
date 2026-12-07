"""Statistics page: totals per period from what the board already keeps.

Pure: it takes Store.stats_rows(), the worker slot entries and the clock, and never calls gh or
se. See docs/superpowers/specs/2026-12-07-statistics-page-design.md for what is exact and what is
an estimate.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from typing import Any

METRICS = ["cards_done", "workers_started", "agent_hours", "prs_opened", "prs_merged"]
PERIODS = ["today", "7d", "30d", "all"]
DAYS = 30

_LABELS = {
    "cards_done": ("Cards finished", "count"),
    "workers_started": ("Workers started", "count"),
    "agent_hours": ("Agent hours", "hours"),
    "prs_opened": ("PRs opened", "count"),
    "prs_merged": ("PRs merged", "count"),
}
# (note when exact, note when an estimate)
_NOTES = {
    "cards_done": ("Cards moved to Done, each card counted once.",) * 2,
    "workers_started": ("Workers kanban-main started (worker slots are kept since 2026-12-07).",) * 2,
    "agent_hours": (
        "Worker time from slot start to release.",
        ("Some workers have no recorded end: it is taken as the card's next move to Testing, "
         "Blocked or Done."),
    ),
    "prs_opened": ("Cards with a PR link, dated by their first move to Testing (links carry no date).",) * 2,
    "prs_merged": (
        "PRs merged by the board's review.",
        ("Includes cards with a PR that reached Done without the board's review: merged by hand, "
         "or possibly closed."),
    ),
}
# a released worker without `ended` stopped at the card's next move into one of these
_FINISH = {"testing", "uat", "done", "blocked", "cancelled"}
# columns where a still-"running" slot is over (kanban_ui.autopilot.slots.finished_state;
# testing only with a PR link): the sync releases it within a minute
_OVER = {"uat", "done", "blocked", "cancelled"}


def _card_finished(tid: str, moves: dict, prs: set) -> bool:
    if not moves.get(tid):
        return False
    status = moves[tid][-1][1]
    return status in _OVER or (status == "testing" and tid in prs)


def _ts(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        t = datetime.fromisoformat(value)
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=UTC)


# key -> [(time, exact)]: a key counts once in a range when any of its times falls in it
Events = dict[Any, list[tuple[datetime, bool]]]


@dataclass
class _Facts:
    counts: dict[str, Events] = field(default_factory=dict)
    intervals: list[tuple[datetime, datetime, bool]] = field(default_factory=list)
    running: int = 0


def _facts(rows: dict, slots: list, pids: set | None, now: datetime) -> _Facts:
    def keep(pid):
        return pids is None or pid in pids

    done: Events = {}
    first_testing: dict[str, datetime] = {}
    moves: dict[str, list[tuple[datetime, str]]] = {}
    for tid, pid, ts, status in rows["moves"]:
        t = _ts(ts)
        if t is None or not keep(pid):
            continue
        moves.setdefault(tid, []).append((t, status))
        if status == "done":
            done.setdefault(tid, []).append((t, True))
        elif status == "testing":
            first_testing.setdefault(tid, t)

    prs = rows["pr_cards"]
    opened: Events = {tid: [(t, False)] for tid, t in first_testing.items() if tid in prs}
    merged: Events = {}
    for tid, pid, ts in rows["merged"]:
        t = _ts(ts)
        if t is not None and keep(pid):
            merged.setdefault(tid, [(t, True)])
    for tid in prs:
        if tid not in merged and tid in done:
            merged[tid] = [(done[tid][0][0], False)]

    f = _Facts()
    workers: Events = {}
    for i, (pid, tid, entry) in enumerate(slots):
        start = _ts(entry.get("started"))
        if start is None or not keep(pid):
            continue
        workers[i] = [(start, True)]
        if entry.get("state") == "running" and not _card_finished(tid, moves, prs):
            f.running += 1
            f.intervals.append((start, max(start, now), True))
            continue
        end = _ts(entry.get("ended"))
        if end is not None:
            f.intervals.append((start, max(start, end), True))
            continue
        end = next((t for t, st in moves.get(tid, []) if t > start and st in _FINISH), None)
        if end is None:
            last = _ts(rows["moved_at"].get(tid))
            end = last if last is not None and last > start else start  # unknown: no time, not exact
        f.intervals.append((start, end, False))

    f.counts = {"cards_done": done, "workers_started": workers, "prs_opened": opened,
                "prs_merged": merged}
    return f


def _in(t: datetime, lo: datetime | None, hi: datetime | None) -> bool:
    return (lo is None or t >= lo) and (hi is None or t < hi)


def _metric(key: str, value: float, exact: bool) -> dict:
    return {"value": value, "exact": exact, "note": _NOTES[key][0 if exact else 1]}


def _totals(f: _Facts, lo: datetime | None, hi: datetime | None) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for key, events in f.counts.items():
        n, exact = 0, True
        for times in events.values():
            hits = [ex for t, ex in times if _in(t, lo, hi)]
            if hits:
                n += 1
                exact = exact and all(hits)
        out[key] = _metric(key, n, exact)
    seconds, exact = 0.0, True
    for a, b, ex in f.intervals:
        a2 = a if lo is None else max(a, lo)
        b2 = b if hi is None else min(b, hi)
        if b2 > a2:
            seconds += (b2 - a2).total_seconds()
            exact = exact and ex
        elif not ex and _in(a, lo, hi):
            exact = False  # a worker whose end is unknown started in this range
    out["agent_hours"] = _metric("agent_hours", round(seconds / 3600, 1), exact)
    return {k: out[k] for k in METRICS}


def _local_midnight(day: date, tz: tzinfo) -> datetime:
    return datetime.combine(day, time(0), tzinfo=tz)


def compute(rows: dict, slots: list, projects: list[tuple[str, str]], *, now: datetime,
            tz: tzinfo, project_id: str | None = None) -> dict[str, Any]:
    """The /api/stats body. ``slots``: [(project_id, task_id, slot entry)] already matched to
    projects; ``projects``: [(id, name)] for the per-project table (empty when filtered)."""
    today = now.astimezone(tz).date()
    bounds = {
        "today": (_local_midnight(today, tz), None),
        "7d": (now - timedelta(days=7), None),
        "30d": (now - timedelta(days=30), None),
        "all": (None, None),
    }
    pids = {project_id} if project_id else None
    facts = _facts(rows, slots, pids, now)
    daily = []
    for back in range(DAYS - 1, -1, -1):
        day = today - timedelta(days=back)
        lo = _local_midnight(day, tz)
        hi = _local_midnight(day + timedelta(days=1), tz)
        t = _totals(facts, lo, hi)
        daily.append({"date": day.isoformat(), **{k: t[k]["value"] for k in METRICS}})
    per_project = []
    if not project_id:
        for pid, name in projects:
            pf = _facts(rows, slots, {pid}, now)
            per_project.append({"id": pid, "name": name,
                                "totals": {p: _totals(pf, *bounds[p]) for p in PERIODS}})
    return {
        "generated_at": now.isoformat(timespec="seconds"),
        "tz": str(tz),
        "project": project_id,
        "periods": PERIODS,
        "metrics": [{"key": k, "label": _LABELS[k][0], "unit": _LABELS[k][1]} for k in METRICS],
        "totals": {p: _totals(facts, *bounds[p]) for p in PERIODS},
        "projects": per_project,
        "daily": daily,
        "running": facts.running,
    }
