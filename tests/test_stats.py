"""Statistics: kanban_ui.stats.compute, Store.stats_rows and GET /api/stats."""
from __future__ import annotations

import itertools
import json
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from kanban_ui import main, stats

PARIS = ZoneInfo("Europe/Paris")
# 2026-12-07 12:00 UTC = 13:00 in Paris; Paris midnight = 2026-12-06 23:00 UTC
NOW = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
PROJECTS = [("a", "Alpha"), ("b", "Beta")]


def rows(moves=(), merged=(), pr_cards=(), moved_at=None):
    return {"moves": list(moves), "merged": list(merged), "pr_cards": set(pr_cards),
            "moved_at": dict(moved_at or {})}


def run(r=None, slots=(), project_id=None, tz=PARIS):
    return stats.compute(r or rows(), list(slots), PROJECTS, now=NOW, tz=tz, project_id=project_id)


def val(body, period, key):
    return body["totals"][period][key]["value"]


def exact(body, period, key):
    return body["totals"][period][key]["exact"]


# ------------------------------------------------------------------ shape


def test_shape():
    body = run()
    assert body["periods"] == ["today", "7d", "30d", "all"]
    assert [m["key"] for m in body["metrics"]] == stats.METRICS
    assert stats.METRICS == ["cards_done", "workers_started", "agent_hours", "prs_opened", "prs_merged"]
    for p in body["periods"]:
        for k in stats.METRICS:
            assert set(body["totals"][p][k]) == {"value", "exact", "note"}
    assert [p["id"] for p in body["projects"]] == ["a", "b"]
    assert len(body["daily"]) == 30
    assert body["daily"][-1]["date"] == "2026-12-07"
    assert body["daily"][0]["date"] == "2026-11-08"
    assert body["running"] == 0


# ------------------------------------------------------------------ cards done


def test_cards_done_distinct_and_today_in_local_tz():
    r = rows(moves=[
        ("T-1", "a", "2026-12-06T23:30:00+00:00", "done"),   # 00:30 Paris today
        ("T-1", "a", "2026-12-07T08:00:00+00:00", "testing"),
        ("T-1", "a", "2026-12-07T09:00:00+00:00", "done"),   # same card again
        ("T-2", "a", "2026-12-06T22:30:00+00:00", "done"),   # 23:30 Paris yesterday
        ("T-3", "b", "2026-11-01T10:00:00+00:00", "done"),   # older than 30 days
    ])
    body = run(r)
    assert val(body, "today", "cards_done") == 1
    assert val(body, "7d", "cards_done") == 2
    assert val(body, "30d", "cards_done") == 2
    assert val(body, "all", "cards_done") == 3
    assert exact(body, "all", "cards_done") is True
    utc = run(r, tz=UTC)
    assert val(utc, "today", "cards_done") == 1  # T-1 at 09:00; T-2 at 22:30 is yesterday in UTC too


# ------------------------------------------------------------------ workers


def test_workers_started_and_bad_started_skipped():
    slots = [
        ("a", "T-1", {"started": "2026-12-07T08:00:00Z", "state": "done", "ended": "2026-12-07T09:00:00Z"}),
        ("a", "T-2", {"started": "2026-12-03T08:00:00Z", "state": "running"}),
        ("b", "T-3", {"started": "garbage", "state": "done"}),
        ("b", "T-4", {"state": "done"}),
    ]
    body = run(slots=slots)
    assert val(body, "today", "workers_started") == 1
    assert val(body, "7d", "workers_started") == 2
    assert exact(body, "7d", "workers_started") is True
    assert body["running"] == 1


# ------------------------------------------------------------------ agent hours


def test_agent_hours_exact_running_and_clipped():
    slots = [
        # ended -> exact, 2 h, half of it before Paris midnight (23:00 UTC)
        ("a", "T-1", {"started": "2026-12-06T22:00:00Z", "ended": "2026-12-07T00:00:00Z", "state": "done"}),
        # still running -> up to now, 2 h today, exact
        ("a", "T-2", {"started": "2026-12-07T10:00:00Z", "state": "running"}),
    ]
    body = run(slots=slots)
    assert val(body, "today", "agent_hours") == 3.0
    assert val(body, "7d", "agent_hours") == 4.0
    assert exact(body, "today", "agent_hours") is True


def test_agent_hours_estimated_from_the_cards_next_finishing_move():
    r = rows(moves=[
        ("T-1", "a", "2026-12-07T07:00:00+00:00", "in_progress"),
        ("T-1", "a", "2026-12-07T09:30:00+00:00", "testing"),
        ("T-1", "a", "2026-12-07T11:00:00+00:00", "done"),
    ], moved_at={"T-1": "2026-12-07T11:00:00+00:00", "T-2": "2026-12-07T08:30:00+00:00"})
    slots = [
        ("a", "T-1", {"started": "2026-12-07T08:00:00Z", "state": "done"}),   # -> testing 09:30
        ("a", "T-2", {"started": "2026-12-07T08:00:00Z", "state": "done"}),   # -> moved_at 08:30
        ("a", "T-3", {"started": "2026-12-07T08:00:00Z", "state": "blocked"}),  # nothing known: 0
    ]
    body = run(r, slots)
    assert val(body, "today", "agent_hours") == 2.0
    assert exact(body, "today", "agent_hours") is False
    # a period with no estimated entry is exact
    assert exact(run(r, slots[:0]), "today", "agent_hours") is True


# ------------------------------------------------------------------ PRs


def test_prs_opened_dated_by_first_move_to_testing():
    r = rows(moves=[
        ("T-1", "a", "2026-12-07T09:00:00+00:00", "testing"),
        ("T-1", "a", "2026-12-07T10:00:00+00:00", "in_progress"),
        ("T-1", "a", "2026-12-07T11:00:00+00:00", "testing"),
        ("T-2", "a", "2026-12-07T09:00:00+00:00", "testing"),  # no PR link
        ("T-3", "b", "2026-12-01T09:00:00+00:00", "testing"),
    ], pr_cards={"T-1", "T-3"})
    body = run(r)
    assert val(body, "today", "prs_opened") == 1
    assert val(body, "7d", "prs_opened") == 2
    assert exact(body, "7d", "prs_opened") is False


def test_prs_merged_exact_from_review_and_estimated_by_hand():
    r = rows(
        moves=[("T-1", "a", "2026-12-07T09:00:00+00:00", "done"),
               ("T-2", "a", "2026-12-05T09:00:00+00:00", "done"),
               ("T-3", "a", "2026-12-07T09:00:00+00:00", "done")],  # no PR: not a merge
        merged=[("T-1", "a", "2026-12-07T08:59:00+00:00")],
        pr_cards={"T-1", "T-2"},
    )
    body = run(r)
    assert val(body, "today", "prs_merged") == 1
    assert exact(body, "today", "prs_merged") is True
    assert val(body, "7d", "prs_merged") == 2
    assert exact(body, "7d", "prs_merged") is False


# ------------------------------------------------------------------ scope


def test_project_filter_and_breakdown():
    r = rows(moves=[("T-1", "a", "2026-12-07T09:00:00+00:00", "done"),
                    ("T-2", "b", "2026-12-07T09:00:00+00:00", "done"),
                    ("T-3", "b", "2026-12-07T09:30:00+00:00", "done")])
    body = run(r)
    assert val(body, "today", "cards_done") == 3
    per = {p["id"]: p["totals"]["today"]["cards_done"]["value"] for p in body["projects"]}
    assert per == {"a": 1, "b": 2}
    only_b = run(r, project_id="b")
    assert val(only_b, "today", "cards_done") == 2
    assert only_b["projects"] == []
    assert only_b["daily"][-1]["cards_done"] == 2


def test_daily_buckets_are_local_days():
    r = rows(moves=[("T-1", "a", "2026-12-06T23:30:00+00:00", "done"),
                    ("T-2", "a", "2026-12-06T22:30:00+00:00", "done")])
    days = {d["date"]: d for d in run(r)["daily"]}
    assert days["2026-12-07"]["cards_done"] == 1
    assert days["2026-12-06"]["cards_done"] == 1
    assert set(days["2026-12-07"]) == {"date", *stats.METRICS}


# ------------------------------------------------------------------ store


def test_store_stats_rows(store):
    t1 = store.create_task("one", project_id="proj")
    t2 = store.create_task("two", project_id="proj")
    t3 = store.create_task("three", project_id="proj")
    store.move_task(t1.id, "testing", actor="claude:T-1")
    # The review runner's normal path: the merge text is the comment of the move to Done.
    store.move_task(t1.id, "done", actor="claude:review", comment="✅ merged #12 at abc1234",
                    expected_from="testing")
    store.add_comment(t2.id, "not ✅ merged #1", actor="user")
    store.move_task(t2.id, "testing", actor="user", comment="not ✅ merged #1")
    # Its fallback: the card had already left Testing, so it only comments.
    store.add_comment(t3.id, "✅ merged #13 at def5678", actor="claude:review")
    store.add_link(t1.id, "pr", "https://github.com/o/r/pull/12")
    r = store.stats_rows()
    assert [(m[0], m[1], m[3]) for m in r["moves"]] == [
        (t1.id, "proj", "testing"), (t1.id, "proj", "done"), (t2.id, "proj", "testing")]
    assert [(m[0], m[1]) for m in r["merged"]] == [(t1.id, "proj"), (t3.id, "proj")]
    assert r["pr_cards"] == {t1.id}
    assert set(r["moved_at"]) >= {t1.id, t2.id}


# ------------------------------------------------------------------ API

_n = itertools.count(1)


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("KANBAN_AUTOPILOT_ROOT", str(tmp_path))
    (tmp_path / "kanban_data").mkdir()
    with TestClient(main.app) as c:
        yield c


def test_api_stats(client, tmp_path):
    from kanban_ui.autopilot import slots
    pid = f"st{next(_n)}"
    name = f"Stats {pid}"
    main._store.create_project(pid, name)
    t = main._store.create_task("card", project_id=pid)
    working = main._store.create_task("in progress", project_id=pid)
    other = main._store.create_task("elsewhere", project_id="default")
    main._store.move_task(t.id, "done", actor="user")
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    (tmp_path / "kanban_data" / (slots.slugify(name) + slots.SUFFIX)).write_text(json.dumps({
        working.id: {"started": now, "state": "running"},
        other.id: {"started": now, "state": "running"},   # card of another project: skipped
        "T-99999": {"started": now, "state": "running"},  # unknown card: skipped
    }))
    r = client.get("/api/stats", params={"project": pid, "tz": "Europe/Paris"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["tz"] == "Europe/Paris"
    assert body["project"] == pid
    assert body["totals"]["today"]["cards_done"]["value"] == 1
    assert body["totals"]["today"]["workers_started"]["value"] == 1
    assert body["running"] == 1
    everything = client.get("/api/stats").json()
    assert everything["tz"] == "UTC"
    assert pid in [p["id"] for p in everything["projects"]]


def test_api_stats_unknown_project_and_tz(client):
    assert client.get("/api/stats", params={"project": "nope-nope"}).status_code == 404
    r = client.get("/api/stats", params={"tz": "Not/AZone"})
    assert r.status_code == 200
    assert r.json()["tz"] == "UTC"


def test_running_slot_on_a_finished_card_is_not_counted_up_to_now():
    """The sync releases such a slot within a minute; until then its hours must not run on."""
    r = rows(moves=[("T-1", "a", "2026-12-07T09:00:00+00:00", "testing"),
                    ("T-2", "a", "2026-12-07T09:00:00+00:00", "testing"),
                    ("T-3", "a", "2026-12-07T09:00:00+00:00", "done")],
             pr_cards={"T-1"})
    slots = [
        ("a", "T-1", {"started": "2026-12-07T08:00:00Z", "state": "running"}),  # testing + PR: over
        ("a", "T-2", {"started": "2026-12-07T08:00:00Z", "state": "running"}),  # testing, no PR: still on
        ("a", "T-3", {"started": "2026-12-07T08:00:00Z", "state": "running"}),  # done: over
    ]
    body = run(r, slots)
    assert body["running"] == 1
    assert val(body, "today", "agent_hours") == 1.0 + 4.0 + 1.0
    assert exact(body, "today", "agent_hours") is False
