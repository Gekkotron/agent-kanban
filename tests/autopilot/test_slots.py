import contextlib
import io
import json
import os
import re
import subprocess
import unittest
from pathlib import Path

import pytest

from kanban_ui.autopilot import config, sync
from kanban_ui.autopilot import slots as kanban

REPO = Path(__file__).resolve().parents[2]


class CapsTests(unittest.TestCase):
    def setUp(self):
        self._get = kanban.get

    def tearDown(self):
        kanban.get = self._get

    def test_board_caps(self):
        def fake(url):
            if url == "/api/settings":
                return {"max_workers_total": 7, "max_workers_per_project": 5, "max_reviewers": 1}
            if url == "/api/projects":
                return {"projects": [
                    {"id": "a", "name": "Alpha App", "max_workers": 3},
                    {"id": "b", "name": "Beta", "max_workers": None},
                ]}
            raise AssertionError(url)
        kanban.get = fake
        self.assertEqual(kanban.caps(), (7, {"alpha-app": 3}, 5))

    def test_fallback_to_config(self):
        def boom(url):
            raise OSError("down")
        kanban.get = boom
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            result = kanban.caps()
        self.assertEqual(result, (config.FALLBACK_TOTAL, {}, config.FALLBACK_PER_PROJECT))
        self.assertIn("kanban: board caps unavailable (down)", err.getvalue())



def test_brief_paths():
    brief = REPO / "kanban_ui" / "autopilot" / "brief"
    for name in ("MAIN_AGENT.md", "first-message.md", "tick-message.md"):
        assert "Kanban/" not in (brief / name).read_text(), name
        assert "/Users/" not in (brief / name).read_text(), name
    assert "scripts/kanban" in (brief / "MAIN_AGENT.md").read_text()
    assert config.brief_path("MAIN_AGENT.md").is_file()


def test_scripts_kanban_from_other_cwd(tmp_path):
    p = subprocess.run([str(REPO / "scripts" / "kanban"), "--help"], cwd=tmp_path,
                       capture_output=True, text=True)
    assert p.returncode == 0
    assert "claim" in p.stdout


def test_config_env_overrides(monkeypatch, tmp_path):
    monkeypatch.setenv("KANBAN_AUTOPILOT_ROOT", str(tmp_path))
    monkeypatch.setenv("KANBAN_SE_BIN", "/x/bin/se")
    monkeypatch.setenv("KANBAN_GH_USER", "someone")
    monkeypatch.setenv("KANBAN_AUTOPILOT_EXCLUDE", "a, b")
    assert config.root() == tmp_path
    assert config.state_dir() == tmp_path / "kanban_data"
    assert config.se_bin() == "/x/bin/se"
    assert config.gh_user() == "someone"
    assert config.exclude_projects() == {"a", "b"}
    assert config.subprocess_env()["PATH"].startswith("/x/bin:")


def test_config_defaults(monkeypatch):
    for k in ("KANBAN_AUTOPILOT_ROOT", "KANBAN_SE_BIN", "KANBAN_GH_USER", "KANBAN_AUTOPILOT_EXCLUDE"):
        monkeypatch.delenv(k, raising=False)
    assert config.root() == REPO
    assert config.gh_user() == "Gekkotron"
    assert config.exclude_projects() == set()
    assert config.se_bin().endswith("/.super.engineering/bin/se")
    assert config.LABEL == "kanban-main"


def test_run_sync_skips_when_se_unreachable(monkeypatch, tmp_path):
    monkeypatch.setenv("KANBAN_AUTOPILOT_ROOT", str(tmp_path))

    class Resp:
        def read(self):
            return b"{}"

    monkeypatch.setattr(sync.urllib.request, "urlopen", lambda *a, **k: Resp())

    def boom(self, worktree):
        raise RuntimeError("no se")

    monkeypatch.setattr(sync.Se, "probe", boom)
    assert sync.run_sync().startswith("skip:")


def test_claim_release_and_summary(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("KANBAN_AUTOPILOT_ROOT", str(tmp_path))
    monkeypatch.setattr(kanban, "caps", lambda: (2, {}, 1))
    monkeypatch.setattr(kanban, "get", lambda url: {"projects": [], "tasks": {}})
    assert kanban.main(["kanban", "claim", "alpha", "T-1"]) == 0
    assert kanban.main(["kanban", "claim", "alpha", "T-2"]) == 3
    assert kanban.main(["kanban", "claim", "alpha", "T-1"]) == 0
    assert kanban.main(["kanban", "set", "alpha", "T-9", "x=1"]) == 1
    assert kanban.main(["kanban", "release", "alpha", "T-1", "bogus"]) == 2
    assert kanban.summary()["running_total"] == 1
    assert kanban.main(["kanban", "release", "alpha", "T-1", "done"]) == 0
    info = kanban.summary()
    assert (info["running_total"], info["free"], info["projects"]) == (0, 2, [])
    state = json.loads((tmp_path / "kanban_data" / "alpha-main-agent-state.json").read_text())
    assert state["T-1"]["owner"] == "kanban-main"
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", state["T-1"]["ended"])
    assert "ended" not in state.get("T-2", {})


def _board(projects, approved):
    """A fake board: projects plus each board id's Approved cards."""
    def fake(url):
        if url == "/api/projects":
            return {"projects": projects}
        if url.startswith("/api/board?project_id="):
            return {"tasks": {"approved": approved.get(url.split("=", 1)[1], [])}}
        raise AssertionError(url)
    return fake


def _running(tmp_path, slug, *cards):
    d = tmp_path / "kanban_data"
    d.mkdir(exist_ok=True)
    (d / f"{slug}-main-agent-state.json").write_text(
        json.dumps({c: {"state": "running"} for c in cards}))


def test_queue_orders_by_project_priority_then_card(monkeypatch, tmp_path):
    monkeypatch.setenv("KANBAN_AUTOPILOT_ROOT", str(tmp_path))
    monkeypatch.setattr(kanban, "se_projects", lambda: {os.path.realpath(tmp_path): "se-1"})
    projects = [
        {"id": "l", "name": "Later", "path": str(tmp_path), "priority": "low"},
        {"id": "n", "name": "Normal", "path": str(tmp_path)},  # no priority field: normal
        {"id": "h", "name": "Hot", "path": str(tmp_path), "priority": "high"},
        {"id": "x", "name": "Gone", "archived": True, "priority": "high"},
    ]
    approved = {
        "l": [{"id": "T-7", "title": "crit but low project", "priority": "critical", "moved_at": "2020-01-01"}],
        "n": [{"id": "T-1", "title": "crit", "priority": "critical", "moved_at": "2026-01-01"},
              {"id": "T-2", "title": "old", "priority": "normal", "moved_at": "2025-01-01"}],
        "h": [{"id": "T-3", "title": "low", "priority": "low", "moved_at": "2026-01-02"},
              {"id": "T-4", "title": "high", "priority": "high", "moved_at": "2026-01-03"}],
        "x": [{"id": "T-5", "title": "archived", "priority": "critical", "moved_at": "2020-01-01"}],
    }
    monkeypatch.setattr(kanban, "get", _board(projects, approved))
    q = kanban.queue()
    assert [r["card"] for r in q] == ["T-4", "T-3", "T-1", "T-2", "T-7"]
    assert q[0] == {"card": "T-4", "title": "high", "priority": "high", "moved_at": "2026-01-03",
                    "slug": "hot", "board_id": "h", "project_priority": "high", "problem": ""}
    assert [r["project_priority"] for r in q] == ["high", "high", "normal", "normal", "low"]


def test_queue_rows_carry_the_project_problem(monkeypatch, tmp_path):
    monkeypatch.setenv("KANBAN_AUTOPILOT_ROOT", str(tmp_path))
    monkeypatch.setattr(kanban, "se_projects", dict)
    projects = [{"id": "a", "name": "NoRepo"},
                {"id": "b", "name": "Unregistered", "path": str(tmp_path)}]
    approved = {"a": [{"id": "T-1"}], "b": [{"id": "T-2"}]}
    monkeypatch.setattr(kanban, "get", _board(projects, approved))
    assert {r["card"]: r["problem"] for r in kanban.queue()} == {
        "T-1": "board project has no repo path", "T-2": "repo not registered in super.engineering"}


def test_unknown_project_priority_counts_as_normal(monkeypatch, tmp_path):
    monkeypatch.setenv("KANBAN_AUTOPILOT_ROOT", str(tmp_path))
    monkeypatch.setattr(kanban, "se_projects", dict)
    projects = [{"id": "l", "name": "Low", "path": str(tmp_path), "priority": "low"},
                {"id": "w", "name": "Weird", "path": str(tmp_path), "priority": "urgent"}]
    approved = {"l": [{"id": "T-1", "moved_at": "2020"}], "w": [{"id": "T-2", "moved_at": "2026"}]}
    monkeypatch.setattr(kanban, "get", _board(projects, approved))
    assert [(r["card"], r["project_priority"]) for r in kanban.queue()] == [
        ("T-2", "normal"), ("T-1", "low")]


def test_projects_rows_sort_by_project_priority(monkeypatch, tmp_path):
    monkeypatch.setenv("KANBAN_AUTOPILOT_ROOT", str(tmp_path))
    monkeypatch.setattr(kanban, "se_projects", dict)
    projects = [
        {"id": "l", "name": "Later", "path": str(tmp_path), "priority": "low"},
        {"id": "n", "name": "Normal", "path": str(tmp_path), "priority": "normal"},
        {"id": "h", "name": "Hot", "path": str(tmp_path), "priority": "high"},
    ]
    approved = {"l": [{"id": "T-3", "priority": "critical", "moved_at": "2020-01-01"}],
                "n": [{"id": "T-1", "priority": "critical", "moved_at": "2026-01-01"}],
                "h": [{"id": "T-2", "priority": "low", "moved_at": "2026-01-02"}]}
    monkeypatch.setattr(kanban, "get", _board(projects, approved))
    rows = kanban.projects({}, 2)
    assert [(r["slug"], r["project_priority"]) for r in rows] == [
        ("hot", "high"), ("normal", "normal"), ("later", "low")]
    assert "high_priority" not in rows[0]


def _claim_setup(monkeypatch, tmp_path, hot_cards, hot_running=(), cold_cards=()):
    monkeypatch.setenv("KANBAN_AUTOPILOT_ROOT", str(tmp_path))
    monkeypatch.setattr(kanban, "caps", lambda: (4, {}, 4))
    monkeypatch.setattr(kanban, "se_projects", lambda: {os.path.realpath(tmp_path): "se-1"})
    projects = [
        {"id": "n", "name": "Normal", "path": str(tmp_path)},
        {"id": "h", "name": "Hot", "path": str(tmp_path), "priority": "high"},
        {"id": "c", "name": "Cold", "path": str(tmp_path), "priority": "high"},
    ]
    approved = {"h": [{"id": c} for c in hot_cards], "c": [{"id": c} for c in cold_cards],
                "n": [{"id": "T-9"}]}
    monkeypatch.setattr(kanban, "get", _board(projects, approved))
    _running(tmp_path, "normal", "T-1", "T-2", *(("T-3",) if not hot_running else ()))
    if hot_running:
        _running(tmp_path, "hot", *hot_running)


def test_claim_holds_last_slot_for_waiting_high_priority_project(monkeypatch, tmp_path, capsys):
    _claim_setup(monkeypatch, tmp_path, hot_cards=["T-5"])
    assert kanban.main(["kanban", "claim", "normal", "T-9"]) == 3
    assert "held for high-priority project(s) hot" in capsys.readouterr().out
    assert kanban.main(["kanban", "claim", "hot", "T-5"]) == 0


def test_claim_not_held_when_high_priority_project_has_no_waiting_card(monkeypatch, tmp_path):
    _claim_setup(monkeypatch, tmp_path, hot_cards=[])
    assert kanban.main(["kanban", "claim", "normal", "T-9"]) == 0


def test_claim_not_held_when_high_priority_project_already_runs(monkeypatch, tmp_path):
    _claim_setup(monkeypatch, tmp_path, hot_cards=["T-5"], hot_running=["T-4"])
    assert kanban.main(["kanban", "claim", "normal", "T-9"]) == 0


def test_two_waiting_high_priority_projects_do_not_block_each_other(monkeypatch, tmp_path, capsys):
    _claim_setup(monkeypatch, tmp_path, hot_cards=["T-5"], cold_cards=["T-6"])
    assert kanban.main(["kanban", "claim", "normal", "T-9"]) == 3
    assert "hot, cold" in capsys.readouterr().out
    assert kanban.main(["kanban", "claim", "cold", "T-6"]) == 0


def test_held_slot_skips_project_without_repo(monkeypatch, tmp_path):
    _claim_setup(monkeypatch, tmp_path, hot_cards=["T-5"])
    projects = [{"id": "n", "name": "Normal", "path": str(tmp_path)},
                {"id": "h", "name": "Hot", "path": str(tmp_path / "missing"), "priority": "high"}]
    monkeypatch.setattr(kanban, "get", _board(projects, {"h": [{"id": "T-5"}]}))
    assert kanban.main(["kanban", "claim", "normal", "T-9"]) == 0


def test_held_slot_skips_project_not_registered_in_super_engineering(monkeypatch, tmp_path):
    _claim_setup(monkeypatch, tmp_path, hot_cards=["T-5"])
    monkeypatch.setattr(kanban, "se_projects", dict)  # the repo is on disk, super.engineering has no project for it
    assert kanban.main(["kanban", "claim", "normal", "T-9"]) == 0


def test_held_slot_ignored_when_board_down(monkeypatch, tmp_path, capsys):
    _claim_setup(monkeypatch, tmp_path, hot_cards=["T-5"])

    def boom(url):
        raise OSError("down")
    monkeypatch.setattr(kanban, "get", boom)
    assert kanban.main(["kanban", "claim", "normal", "T-9"]) == 0
    assert "high-priority projects unavailable (down)" in capsys.readouterr().err


@pytest.mark.parametrize("level", ["normal", "low"])
def test_only_high_projects_hold_a_slot(monkeypatch, tmp_path, level):
    _claim_setup(monkeypatch, tmp_path, hot_cards=["T-5"])
    projects = [{"id": "n", "name": "Normal", "path": str(tmp_path)},
                {"id": "h", "name": "Hot", "path": str(tmp_path), "priority": level}]
    monkeypatch.setattr(kanban, "get", _board(projects, {"h": [{"id": "T-5"}], "n": [{"id": "T-9"}]}))
    assert kanban.main(["kanban", "claim", "normal", "T-9"]) == 0


def test_claim_reads_the_board_before_taking_the_slot_lock(monkeypatch, tmp_path, capsys):
    _claim_setup(monkeypatch, tmp_path, hot_cards=["T-5"])
    board, se, held = kanban.get, kanban.se_projects, {"lock": False}
    real_locked = kanban.locked

    @contextlib.contextmanager
    def watching_lock(*a, **kw):
        with real_locked(*a, **kw):
            held["lock"] = True
            try:
                yield
            finally:
                held["lock"] = False

    def no_io_under_lock(fn):
        def wrapper(*a, **kw):
            assert not held["lock"], f"{fn.__name__} called while holding the slot lock"
            return fn(*a, **kw)
        wrapper.__name__ = getattr(fn, "__name__", "call")
        return wrapper

    monkeypatch.setattr(kanban, "locked", watching_lock)
    monkeypatch.setattr(kanban, "get", no_io_under_lock(board))
    monkeypatch.setattr(kanban, "se_projects", no_io_under_lock(se))
    assert kanban.main(["kanban", "claim", "normal", "T-9"]) == 3
    assert "held for high-priority project(s) hot" in capsys.readouterr().out
    assert kanban.main(["kanban", "claim", "hot", "T-5"]) == 0


def test_queue_cli(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("KANBAN_AUTOPILOT_ROOT", str(tmp_path))
    monkeypatch.setattr(kanban, "caps", lambda: (4, {}, 2))
    monkeypatch.setattr(kanban, "se_projects", dict)
    projects = [{"id": "h", "name": "Hot", "path": str(tmp_path), "priority": "high"},
                {"id": "l", "name": "Cool", "path": str(tmp_path), "priority": "low"}]
    monkeypatch.setattr(kanban, "get", _board(projects, {"h": [{"id": "T-3", "title": "Do it"}],
                                                          "l": [{"id": "T-4", "title": "Later"}]}))
    assert kanban.main(["kanban", "queue"]) == 0
    out = capsys.readouterr().out
    assert "T-3" in out and "HIGH" in out and "Do it" in out
    assert "LOW" in out and out.index("T-3") < out.index("T-4")
    assert kanban.main(["kanban", "queue", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["queue"][0]["card"] == "T-3"
