import contextlib
import io
import json
import subprocess
import unittest
from pathlib import Path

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
