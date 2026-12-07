import json
import subprocess

from kanban_ui.autopilot import config, tick


class FakeSe:
    def __init__(self, state=None, error=None, send_error=None, phase=None):
        self.state, self.error, self.send_error, self.phase = state, error, send_error, phase
        self.opened, self.sent = [], []

    def agent_state(self, worktree, label):
        if self.error:
            raise RuntimeError(self.error)
        return None if self.state is None else (self.state, self.phase)

    def open_tab(self, worktree, label, prompt):
        self.opened.append((worktree, label, prompt))

    def send(self, worktree, label, prompt):
        if isinstance(self.send_error, Exception):
            raise self.send_error
        if self.send_error:
            raise RuntimeError(self.send_error)
        self.sent.append((worktree, label, prompt))


def summ(approved=0, running=0, free=4, problem=None):
    return lambda: {"projects": [{"slug": "a", "approved": approved, "problem": problem}],
                    "running_total": running, "free": free}


def go(se, summary, force=False):
    notes = []
    return tick.run_tick(force, se=se, summary=summary, notify=notes.append), notes


def test_tick_nothing_to_do():
    se = FakeSe()
    r, _ = go(se, summ())
    assert r == "skip: nothing to do (approved=0 running=0)"
    assert not se.opened and not se.sent


def test_tick_force_runs_anyway():
    se = FakeSe(state="idle")
    r, _ = go(se, summ(), force=True)
    assert r.startswith("tick sent")
    assert len(se.sent) == 1


def test_tick_opens_missing_agent():
    se = FakeSe(state=None)
    r, notes = go(se, summ(approved=2))
    assert r == "opened kanban-main (approved=2)"
    assert se.opened == [(str(config.root()), "kanban-main", tick._read("first-message.md"))]
    assert notes == ["kanban-main started (2 approved cards)."]
    assert not any("Enter" in n for n in notes)


def test_tick_sends_when_idle():
    se = FakeSe(state="idle")
    r, _ = go(se, summ(approved=1, running=2, free=3))
    assert r == "tick sent (approved=1 running=2 free=3)"
    assert se.sent == [(str(config.root()), "kanban-main", tick._read("tick-message.md"))]


def test_tick_send_failure():
    r, _ = go(FakeSe(state="idle", send_error="boom"), summ(approved=1))
    assert r == "send failed: boom"


def test_tick_prompt_pending_is_a_status_not_an_error():
    se = FakeSe(state="idle", send_error=tick.SeError("se agent send failed (4): prompt_pending: x",
                                                       ("prompt_pending",)))
    r, notes = go(se, summ(approved=1))
    assert r == "skip: kanban-main has a prompt waiting, press Enter in its tab"
    assert notes == ["Press Enter in the kanban-main tab: a prompt is waiting there."]


def test_tick_skips_busy_agent():
    se = FakeSe(state="working")
    r, _ = go(se, summ(approved=1))
    assert r == "skip: kanban-main is working"
    assert not se.sent and not se.opened


def test_tick_sends_when_working_but_phase_idle():
    # se keeps state "working" while kanban-main thinks launched agents still run; phase says it is idle
    se = FakeSe(state="working", phase="idle")
    r, _ = go(se, summ(approved=1, running=2, free=2))
    assert r == "tick sent (approved=1 running=2 free=2)"
    assert len(se.sent) == 1
    assert tick.last_main()["state"] == "idle"


def test_tick_skips_working_and_running():
    se = FakeSe(state="working", phase="running")
    r, _ = go(se, summ(approved=1))
    assert r == "skip: kanban-main is working (running)"
    assert not se.sent and not se.opened
    assert tick.last_main()["state"] == "working"


def test_tick_se_unreachable():
    r, _ = go(FakeSe(error="down"), summ(approved=1))
    assert r == "skip: super.engineering not reachable (down)"


def test_tick_board_unreachable():
    def bad():
        raise OSError("nope")
    r, _ = go(FakeSe(), bad)
    assert r == "skip: board not reachable (nope)"


def test_tick_ignores_projects_with_problem():
    r, _ = go(FakeSe(state="idle"), summ(approved=3, problem="no repo"))
    assert r == "skip: nothing to do (approved=0 running=0)"


def test_real_se_command_lines(monkeypatch):
    monkeypatch.setenv("KANBAN_SE_BIN", "/x/bin/se")
    calls = []
    agents = {"response": {"agents": [{"label": "other", "state": "idle"},
                                      {"label": "kanban-main", "state": "", "phase": "idle"}]}}

    def fake_run(argv, **kw):
        calls.append((argv, kw))
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(agents), stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    se = tick.TickSe()
    assert se.agent_state("/r", "kanban-main") == ("unknown", "idle")
    assert se.agent_state("/r", "missing") is None
    se.open_tab("/r", "kanban-main", "hello")
    se.send("/r", "kanban-main", "tock")
    assert calls[0][0] == ["/x/bin/se", "agents", "list", "--worktree", "/r", "--output", "json"]
    assert calls[2][0] == ["/x/bin/se", "layout", "run", "tabs", "--worktree", "/r", "--standalone",
                           "--provider", "claude", "--label", "kanban-main",
                           "--prompt", "hello", "--output", "json"]
    assert "--prefill" not in calls[2][0]  # the first message is submitted on launch, no Enter needed
    assert calls[3][0] == ["/x/bin/se", "agent", "send", "--worktree", "/r", "--to", "label:kanban-main",
                           "--prompt", "tock", "--output", "json"]
    for _, kw in calls:
        assert kw["env"]["PATH"] == config.subprocess_env()["PATH"]
        assert kw["timeout"]


def test_agent_state_without_phase(monkeypatch):
    agents = {"response": {"agents": [{"label": "kanban-main", "state": "working"}]}}
    monkeypatch.setattr(subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(
        argv, 0, stdout=json.dumps(agents), stderr=""))
    assert tick.TickSe().agent_state("/r", "kanban-main") == ("working", None)


def test_se_failure_raises(monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(argv, 1, "", "bad"))
    try:
        tick.TickSe().agent_state("/r", "kanban-main")
    except RuntimeError as e:
        assert "bad" in str(e)
    else:
        raise AssertionError


def test_tick_prompts_substitute_root_and_board(monkeypatch, tmp_path):
    monkeypatch.setenv("KANBAN_AUTOPILOT_ROOT", str(tmp_path))
    monkeypatch.setenv("KANBAN_HOST", "127.0.0.1")
    monkeypatch.setenv("KANBAN_PORT", "4321")
    se = FakeSe(state=None)
    go(se, summ(approved=1))
    first = se.opened[0][2]
    assert str(tmp_path) in first and "http://127.0.0.1:4321" in first
    assert "{root}" not in first and "{board}" not in first
    se2 = FakeSe(state="idle")
    go(se2, summ(approved=1))
    tick_msg = se2.sent[0][2]
    assert str(tmp_path) in tick_msg and "{root}" not in tick_msg


def test_se_failure_reads_json_errors(monkeypatch):
    answer = {"kind": "agent_send", "response": {"targets": [
        {"ok": False, "target": {"kind": "id", "stable_target_id": "terminal:" + "f" * 36},
         "error": {"code": "prompt_pending", "message": "the previous prompt has not started yet"}}]}}
    monkeypatch.setattr(subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(
        argv, 4, json.dumps(answer), ""))
    try:
        tick.TickSe().send("/r", "kanban-main", "tock")
    except tick.SeError as e:
        assert e.codes == ("prompt_pending",)
        assert str(e) == "se agent send failed (4): prompt_pending: the previous prompt has not started yet"
    else:
        raise AssertionError


def test_se_failure_top_level_error(monkeypatch):
    answer = {"error": {"code": "not_found", "message": "no such worktree"}}
    monkeypatch.setattr(subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(
        argv, 2, "", json.dumps(answer)))
    try:
        tick.TickSe().agent_state("/r", "kanban-main")
    except tick.SeError as e:
        assert e.codes == ("not_found",) and "not_found: no such worktree" in str(e)
    else:
        raise AssertionError
