"""GET /api/agents and worker info on cards."""
from __future__ import annotations

import itertools
import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from kanban_ui import main
from kanban_ui.autopilot import tick
from kanban_ui.automation import rules as rules_mod
from kanban_ui.review import REVIEW_KEY

_n = itertools.count(1)


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("KANBAN_AUTOPILOT_ROOT", str(tmp_path))
    (tmp_path / "kanban_data").mkdir()
    with TestClient(main.app) as c:
        yield c


def _project(name):
    pid = f"ag{next(_n)}"
    main._store.create_project(pid, name)
    return pid


def _slot_file(tmp_path, name, data):
    from kanban_ui.autopilot import slots
    p = tmp_path / "kanban_data" / (slots.slugify(name) + slots.SUFFIX)
    p.write_text(data if isinstance(data, str) else json.dumps(data))


def _slot(wt="/a/b/wt-1", started="2026-12-07T10:00:00Z", state="running", branch="feat/x"):
    return {"label": "L", "branch": branch, "worktree": wt, "started": started, "state": state}


def _setup(tmp_path, name, slots_for):
    """slots_for: list of (slot kwargs). Creates a project with one card per slot."""
    pid = _project(name)
    data, ids = {}, []
    for kw in slots_for:
        t = main._store.create_task("card " + name, project_id=pid)
        data[t.id] = _slot(**kw)
        ids.append(t.id)
    _slot_file(tmp_path, name, data)
    return pid, ids


def _mine(body, ids):
    return [w for w in body["workers"] if w["task_id"] in ids]


def test_running_worker_listed(client, tmp_path):
    pid, ids = _setup(tmp_path, "Nidoo Web", [{}, {"state": "done"}])
    body = client.get("/api/agents").json()
    ws = _mine(body, ids)
    assert len(ws) == 1
    w = ws[0]
    assert w["task_id"] == ids[0] and w["project_id"] == pid
    assert w["project_name"] == "Nidoo Web" and w["title"] == "card Nidoo Web"
    assert w["branch"] == "feat/x" and w["worktree"] == "wt-1"
    assert w["started"] == "2026-12-07T10:00:00Z" and w["agent"] is None


def test_worker_agent_status_and_sort(client, tmp_path):
    _, ids = _setup(tmp_path, "Sort Proj", [{"started": "2026-12-07T09:00:00Z"},
                                            {"started": "2026-12-07T11:00:00Z"}])
    before = client.get("/api/agents").json()
    assert [w["task_id"] for w in _mine(before, ids)] == ids
    r = client.put(f"/api/tasks/{ids[1]}/agent-status", json={"state": "question"})
    assert r.status_code == 200
    body = client.get("/api/agents").json()
    ws = body["workers"]
    assert ws[0]["task_id"] == ids[1] and ws[0]["agent"]["state"] == "question"
    assert [w["task_id"] for w in _mine(body, ids)] == [ids[1], ids[0]]
    assert body["counts"]["needs_me"] == 1
    assert body["counts"]["workers"] == len(ws) == 2


def test_unknown_card_in_slot_is_skipped(client, tmp_path):
    _project("Ghost")
    _slot_file(tmp_path, "Ghost", {"T-99999": _slot()})
    assert client.get("/api/agents").json()["workers"] == []


@pytest.mark.parametrize("content", ["[1,2]", "{not json", b"\xff\xfe", "DIR"])
def test_corrupt_slot_file_is_ignored(client, tmp_path, content):
    from kanban_ui.autopilot import slots
    pid = _project("Broken")
    t = main._store.create_task("c", project_id=pid)
    path = tmp_path / "kanban_data" / (slots.slugify("Broken") + slots.SUFFIX)
    if content == "DIR":
        path.mkdir()
    elif isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content)
    r = client.get("/api/agents")
    assert r.status_code == 200 and r.json()["workers"] == []
    assert client.get(f"/api/board?project={pid}").status_code == 200
    assert client.get(f"/api/tasks/{t.id}").status_code == 200


def test_slug_collision_cards_stay_in_own_project(client, tmp_path):
    a, ids_a = _setup(tmp_path, "Col Proj", [{}])
    b = _project("col-proj")
    other = main._store.create_task("other", project_id=b)
    body = client.get("/api/agents").json()
    assert [w["task_id"] for w in body["workers"] if w["task_id"] in ids_a + [other.id]] == ids_a
    assert client.get(f"/api/tasks/{other.id}").json()["worker"] is None
    assert client.get(f"/api/tasks/{ids_a[0]}").json()["worker"] is not None


def test_stale_question_not_counted(client, tmp_path):
    _, ids = _setup(tmp_path, "Stale Proj", [{}])
    client.put(f"/api/tasks/{ids[0]}/agent-status", json={"state": "question"})
    fresh = client.get("/api/agents").json()
    assert fresh["counts"]["needs_me"] == 1 and _mine(fresh, ids)[0]["stale"] is False
    old = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat(timespec="seconds")
    with main._store._lock:
        main._store._conn.execute("UPDATE task_agent_status SET updated_at=? WHERE task_id=?", (old, ids[0]))
    body = client.get("/api/agents").json()
    assert body["counts"]["needs_me"] == 0 and _mine(body, ids)[0]["stale"] is True


def test_sort_key_tolerates_non_string_started(client, tmp_path):
    _, ids = _setup(tmp_path, "Odd Proj", [{"started": 5}, {"started": "2026-12-07T10:00:00Z"}])
    assert client.get("/api/agents").status_code == 200


def _fake_autopilot(enabled, state, state_at, last_at):
    class R:
        def status(self):
            return {"enabled": enabled, "main": {"state": state, "at": state_at},
                    "tick": {"last_at": last_at, "last_result": "r", "last_error": None}}
    return R()


@pytest.mark.parametrize("enabled,state_at,last_at,expected", [
    (False, "2026-12-07T10:00:00Z", "2026-12-07T10:00:05+00:00", None),
    (True, "2026-12-07T10:00:00Z", "2026-12-07T10:05:00+00:00", None),
    (True, "2026-12-07T10:00:00Z", "2026-12-07T10:00:05+00:00", "working"),
    (True, "2026-12-07T10:00:00Z", None, "working"),
])
def test_main_state_freshness(client, enabled, state_at, last_at, expected):
    saved, main._autopilot = main._autopilot, _fake_autopilot(enabled, "working", state_at, last_at)
    try:
        m = client.get("/api/agents").json()["main"]
    finally:
        main._autopilot = saved
    assert m["state"] == expected and m["state_at"] == state_at and m["enabled"] is enabled


def test_worktree_is_basename(client, tmp_path):
    _setup(tmp_path, "Base Proj", [{"wt": "/x/y/z/wt-9"}, {"wt": ""}])
    for w in client.get("/api/agents").json()["workers"]:
        assert "/" not in (w["worktree"] or "")


def test_jobs_listed(client, tmp_path, monkeypatch):
    def fake_start(self, job):
        self._running[(job["key"], job["task_id"])] = {**job, "pid": None, "started_at": "2026-12-07T10:00:00Z"}

    monkeypatch.setattr(rules_mod.CommandRunner, "_start", fake_start)
    pid = _project("Jobs Proj")
    t = main._store.create_task("review me", project_id=pid, status="testing")
    rules_mod._commands._running[(REVIEW_KEY, t.id)] = {
        "rule": "review", "key": REVIEW_KEY, "task_id": t.id, "pid": None,
        "started_at": "2026-12-07T10:00:00Z"}
    try:
        body = client.get("/api/agents").json()
    finally:
        rules_mod._commands._running.pop((REVIEW_KEY, t.id), None)
    job = next(j for j in body["jobs"] if j["task_id"] == t.id)
    assert job["status"] == "running" and job["rule"] == "review"
    assert job["started_at"] == "2026-12-07T10:00:00Z" and job["position"] is None
    assert job["project_id"] == pid and job["title"] == "review me"
    assert body["counts"]["jobs_running"] >= 1


def test_agents_without_runner(client):
    saved, main._autopilot = main._autopilot, None
    try:  # restored before the lifespan shutdown, which stops the runner
        r = client.get("/api/agents")
    finally:
        main._autopilot = saved
    assert r.status_code == 200
    m = r.json()["main"]
    assert m["state"] is None and m["label"] == "kanban-main"
    assert m["tick"] == {"last_at": None, "last_result": None, "last_error": None}


@pytest.mark.parametrize("status", ["done", "uat", "cancelled"])
def test_finished_card_not_listed_as_running(client, tmp_path, status):
    # the slot still says running (nobody released it yet), but the card is finished
    pid, ids = _setup(tmp_path, "Finished " + status, [{}])
    main._store.move_task(ids[0], status, actor="user")
    assert _mine(client.get("/api/agents").json(), ids) == []
    board = client.get(f"/api/board?project={pid}").json()["tasks"]
    assert [c["worker"] for c in board[status] if c["id"] == ids[0]] == [None]


def test_board_and_task_carry_worker(client, tmp_path):
    pid, ids = _setup(tmp_path, "Board Proj", [{}])
    plain = main._store.create_task("plain", project_id=pid)
    board = client.get(f"/api/board?project={pid}").json()["tasks"]
    cards = {c["id"]: c for col in board.values() for c in col}
    assert cards[ids[0]]["worker"] == {"started": "2026-12-07T10:00:00Z", "branch": "feat/x", "worktree": "wt-1"}
    assert cards[plain.id]["worker"] is None
    assert client.get(f"/api/tasks/{ids[0]}").json()["worker"]["branch"] == "feat/x"
    assert client.get(f"/api/tasks/{plain.id}").json()["worker"] is None


class _Se:
    def __init__(self, state):
        self.state = state

    def agent_state(self, root, label):
        return None if self.state is None else (self.state, "running")

    def open_tab(self, *a):
        pass


@pytest.mark.parametrize("given,expected", [("working", "working"), (None, "missing")])
def test_tick_records_main_state(given, expected, monkeypatch):
    monkeypatch.setattr(tick, "_main", {"state": None, "at": None})
    tick._decide(True, _Se(given), lambda: {"projects": []}, lambda m: None)
    m = tick.last_main()
    assert m["state"] == expected and m["at"]


def test_tick_text_has_no_absolute_paths(client):
    class R:
        def status(self):
            return {"enabled": True, "main": {},
                    "tick": {"last_at": "t", "last_result": "opened /x/y/z",
                             "last_error": "se failed: [Errno 2] No such file: '/x/y/bin/se'"}}
    saved, main._autopilot = main._autopilot, R()
    try:
        t = client.get("/api/agents").json()["main"]["tick"]
    finally:
        main._autopilot = saved
    assert "/x/" not in json.dumps(t)
    assert "'se'" in t["last_error"] and t["last_result"] == "opened z"


@pytest.mark.parametrize("text,expected", [
    ("[Errno 2] No such file or directory: '/a/b/.super.engineering/bin/se'",
     "[Errno 2] No such file or directory: 'se'"),
    ("http://h:1/api/x", "http://h:1/api/x"),
    ("approved=5/7", "approved=5/7"),
    ("and/or", "and/or"),
    ("/x/y/z failed", "z failed"),
])
def test_no_paths_only_strips_real_paths(text, expected):
    from kanban_ui.agents import _no_paths
    assert _no_paths(text) == expected


def test_release_finished_reads_real_card_json(client, tmp_path):
    from kanban_ui.autopilot import slots
    pid, ids = _setup(tmp_path, "Release Proj", [{}, {}, {}])
    done_pr, merged, working = ids
    main._store.add_link(done_pr, "pr", "https://github.com/o/r/pull/1")
    main._store.move_task(done_pr, "testing", actor="user")
    main._store.move_task(merged, "done", actor="user")
    main._store.move_task(working, "testing", actor="user")  # no PR link yet

    def task(cid):
        r = client.get(f"/api/tasks/{cid}?history_limit=0")
        r.raise_for_status()
        return r.json()

    got = slots.release_finished(task, tmp_path / "kanban_data")
    assert sorted(c for _, c, _ in got) == sorted([done_pr, merged])
    left = _mine(client.get("/api/agents").json(), ids)
    assert [w["task_id"] for w in left] == [working]


def test_workers_counted_per_project(client, tmp_path):
    pa, _ = _setup(tmp_path, "Count A", [{}, {}, {"state": "done"}])
    pb, ids_b = _setup(tmp_path, "Count B", [{}])
    pc, _ = _setup(tmp_path, "Count C", [{"state": "done"}])
    main._store.move_task(ids_b[0], "done")
    by = client.get("/api/agents").json()["counts"]["workers_by_project"]
    assert by.get(pa) == 2
    assert pb not in by and pc not in by
