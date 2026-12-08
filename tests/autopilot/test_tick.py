import json
import subprocess

import pytest

from kanban_ui.autopilot import config, tick


@pytest.fixture(autouse=True)
def _fresh_counter(monkeypatch):
    monkeypatch.setitem(tick._fresh, "ticks", 0)
    monkeypatch.delenv("KANBAN_MAIN_FRESH_EVERY", raising=False)
    monkeypatch.setitem(tick._fresh, "cleared", False)
    monkeypatch.setitem(tick._told, "sig", None)


@pytest.fixture(autouse=True)
def notes_file(monkeypatch, tmp_path):
    """The main agent's notes file, already written: a fresh start is allowed."""
    path = tmp_path / "main-agent-notes.md"
    path.write_text("## Standing instructions\n\n## Open questions\n")
    monkeypatch.setattr(tick, "_notes_path", lambda: path)
    return path


class FakeSe:
    def __init__(self, state=None, error=None, send_error=None, phase=None, clear_error=None):
        self.state, self.error, self.send_error, self.phase = state, error, send_error, phase
        self.clear_error = clear_error
        self.opened, self.sent, self.cleared, self.abandoned = [], [], [], []
        self.pending_sends = 0  # sends that answer prompt_pending before one goes through
        self.abandon_error = None

    def agent_state(self, worktree, label):
        if self.error:
            raise RuntimeError(self.error)
        return None if self.state is None else (self.state, self.phase)

    def open_tab(self, worktree, label, prompt):
        self.opened.append((worktree, label, prompt))

    def send(self, worktree, label, prompt):
        if self.pending_sends:
            self.pending_sends -= 1
            raise tick.SeError("se agent send failed (4): prompt_pending: held", ("prompt_pending",))
        if isinstance(self.send_error, Exception):
            raise self.send_error
        if self.send_error:
            raise RuntimeError(self.send_error)
        self.sent.append((worktree, label, prompt))

    def clear(self, worktree, label):
        if isinstance(self.clear_error, Exception):
            raise self.clear_error
        if self.clear_error:
            raise RuntimeError(self.clear_error)
        self.cleared.append((worktree, label))

    def abandon(self, worktree, label):
        if self.abandon_error:
            raise RuntimeError(self.abandon_error)
        self.abandoned.append((worktree, label))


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


# ---- fresh start: the tick clears kanban-main's conversation every N ticks ----

def _fresh_msg():
    return tick._read("first-message.md") + "\n\n" + tick._read("tick-message.md")


def test_fresh_every_default_and_env(monkeypatch):
    assert config.fresh_every() == 6
    monkeypatch.setenv("KANBAN_MAIN_FRESH_EVERY", "3")
    assert config.fresh_every() == 3
    monkeypatch.setenv("KANBAN_MAIN_FRESH_EVERY", "0")
    assert config.fresh_every() == 0
    for bad in ("x", "-2", ""):
        monkeypatch.setenv("KANBAN_MAIN_FRESH_EVERY", bad)
        assert config.fresh_every() == 6, bad


def test_tick_fresh_start_after_budget(monkeypatch):
    monkeypatch.setenv("KANBAN_MAIN_FRESH_EVERY", "3")
    se = FakeSe(state="idle")
    for _ in range(3):
        r, _ = go(se, summ(approved=1))
        assert r == "tick sent (approved=1 running=0 free=4)"
    assert not se.cleared
    r, _ = go(se, summ(approved=1))
    assert r == "fresh start + tick sent (approved=1 running=0 free=4)"
    assert se.cleared == [(str(config.root()), "kanban-main")]
    assert se.sent[-1] == (str(config.root()), "kanban-main", _fresh_msg())
    # the fresh message counts as the new conversation's first tick
    for _ in range(2):
        go(se, summ(approved=1))
    assert len(se.cleared) == 1
    r, _ = go(se, summ(approved=1))
    assert r.startswith("fresh start + tick sent")
    assert len(se.cleared) == 2


def test_tick_every_one_clears_each_tick(monkeypatch):
    monkeypatch.setenv("KANBAN_MAIN_FRESH_EVERY", "1")
    se = FakeSe(state="idle")
    go(se, summ(approved=1))  # nothing sent to this conversation yet since the board started
    go(se, summ(approved=1))
    go(se, summ(approved=1))
    assert len(se.cleared) == 2


def test_tick_fresh_zero_never_clears(monkeypatch):
    monkeypatch.setenv("KANBAN_MAIN_FRESH_EVERY", "0")
    se = FakeSe(state="idle")
    for _ in range(20):
        go(se, summ(approved=1))
    assert not se.cleared and len(se.sent) == 20


def test_tick_never_clears_a_busy_agent(monkeypatch):
    monkeypatch.setenv("KANBAN_MAIN_FRESH_EVERY", "1")
    monkeypatch.setitem(tick._fresh, "ticks", 5)
    se = FakeSe(state="working", phase="running")
    r, _ = go(se, summ(approved=1))
    assert r == "skip: kanban-main is working (running)"
    assert not se.cleared and not se.sent


def test_tick_clear_failure_falls_back_to_plain_tick(monkeypatch):
    monkeypatch.setenv("KANBAN_MAIN_FRESH_EVERY", "2")
    monkeypatch.setitem(tick._fresh, "ticks", 2)
    se = FakeSe(state="idle", clear_error="nope")
    r, _ = go(se, summ(approved=1))
    assert r == "tick sent (approved=1 running=0 free=4); fresh start failed: nope"
    assert se.sent == [(str(config.root()), "kanban-main",
                        tick._read("tick-message.md") + "\n\n" + tick._read("save-notes-message.md"))]
    se.clear_error = None
    r, _ = go(se, summ(approved=1))  # still over budget: tries again on the next tick
    assert r.startswith("fresh start + tick sent")


def test_tick_clear_prompt_pending_is_a_status(monkeypatch):
    monkeypatch.setitem(tick._fresh, "ticks", 6)
    se = FakeSe(state="idle", clear_error=tick.SeError("x", ("prompt_pending",)))
    r, notes = go(se, summ(approved=1))
    assert r == "skip: kanban-main has a prompt waiting, press Enter in its tab"
    assert notes == ["Press Enter in the kanban-main tab: a prompt is waiting there."]
    assert not se.sent


def test_tick_send_failure_after_clear(monkeypatch):
    monkeypatch.setitem(tick._fresh, "ticks", 6)
    se = FakeSe(state="idle", send_error="boom")
    r, _ = go(se, summ(approved=1))
    assert r == "send failed: boom"
    assert len(se.cleared) == 1
    se.send_error = None
    r, _ = go(se, summ(approved=1))  # the conversation is new: it gets its first message, no second /clear
    assert r.startswith("fresh start + tick sent")
    assert se.sent[-1][2] == _fresh_msg()
    assert len(se.cleared) == 1
    assert tick._fresh == {"ticks": 1, "cleared": False}


def test_opening_the_tab_is_a_fresh_start(monkeypatch):
    monkeypatch.setenv("KANBAN_MAIN_FRESH_EVERY", "2")
    monkeypatch.setitem(tick._fresh, "ticks", 9)
    se = FakeSe(state=None)
    go(se, summ(approved=1))
    se.state = "idle"
    go(se, summ(approved=1))
    go(se, summ(approved=1))
    assert not se.cleared
    go(se, summ(approved=1))
    assert len(se.cleared) == 1


def test_real_se_clear_types_slash_clear(monkeypatch):
    monkeypatch.setenv("KANBAN_SE_BIN", "/x/bin/se")
    calls = []

    def fake_run(argv, **kw):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout="{}", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    tick.TickSe().clear("/r", "kanban-main")
    # then it waits for se to stop tracking that delivery, not a fixed sleep
    assert calls == [["/x/bin/se", "agent", "send", "--worktree", "/r", "--to", "label:kanban-main",
                      "--prompt", "/clear", "--output", "json"],
                     ["/x/bin/se", "agent", "wait", "--worktree", "/r", "--to", "label:kanban-main",
                      "--idle", "--timeout-ms", "15000", "--output", "json"]]
    assert tick.CLEAR_WAIT_MS / 1000 < tick.sync.TIMEOUT


def test_real_se_clear_takes_prompt_stalled_as_settled(monkeypatch):
    # /clear starts no provider turn, so the wait ends with prompt_stalled: expected, not a failed clear
    stalled = {"error": {"code": "prompt_stalled", "message": "the turn did not start"}}

    def fake_run(argv, **kw):
        if argv[2] == "wait":
            return subprocess.CompletedProcess(argv, 4, stdout=json.dumps(stalled), stderr="")
        return subprocess.CompletedProcess(argv, 0, stdout="{}", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    tick.TickSe().clear("/r", "kanban-main")


def test_real_se_clear_raises_when_the_send_fails(monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(argv, 1, "", "bad"))
    with pytest.raises(tick.SeError):
        tick.TickSe().clear("/r", "kanban-main")


def test_real_se_abandon_interrupts(monkeypatch):
    monkeypatch.setenv("KANBAN_SE_BIN", "/x/bin/se")
    calls = []

    def fake_run(argv, **kw):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout="{}", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    tick.TickSe().abandon("/r", "kanban-main")
    assert calls == [["/x/bin/se", "agent", "interrupt", "--worktree", "/r", "--to", "label:kanban-main",
                      "--output", "json"]]


# ---- se still answers prompt_pending after /clear (it starts no provider turn) ----

def test_tick_prompt_pending_after_clear_is_abandoned_and_sent(monkeypatch):
    monkeypatch.setitem(tick._fresh, "ticks", 6)
    se = FakeSe(state="idle")
    se.pending_sends = 1
    r, notes = go(se, summ(approved=1))
    assert r == "fresh start + tick sent (approved=1 running=0 free=4)"
    assert se.abandoned == [(str(config.root()), "kanban-main")]
    assert [m[2] for m in se.sent] == [_fresh_msg()]
    assert not notes  # no "press Enter": nothing a human can submit is held
    assert tick._fresh == {"ticks": 1, "cleared": False}


def test_tick_stuck_after_clear_is_an_error_and_never_clears_twice(monkeypatch):
    monkeypatch.setitem(tick._fresh, "ticks", 6)
    se = FakeSe(state="idle")
    se.pending_sends = 4
    for _ in range(2):
        r, notes = go(se, summ(approved=1))
        # not a "skip:": the runner records it as the tick's last error
        assert r.startswith("send failed: kanban-main takes no prompt after /clear")
        assert "prompt_pending" in r and not notes
    assert len(se.cleared) == 1 and len(se.abandoned) == 2 and not se.sent
    r, _ = go(se, summ(approved=1))  # the tab takes prompts again: first message, still no second /clear
    assert r.startswith("fresh start + tick sent")
    assert se.sent[-1][2] == _fresh_msg()
    assert len(se.cleared) == 1


def test_tick_abandon_failure_after_clear_is_an_error(monkeypatch):
    monkeypatch.setitem(tick._fresh, "ticks", 6)
    se = FakeSe(state="idle")
    se.pending_sends, se.abandon_error = 1, "no interrupt"
    r, _ = go(se, summ(approved=1))
    assert r.startswith("send failed: kanban-main takes no prompt after /clear (no interrupt")
    assert tick._fresh["cleared"] is True


# ---- nothing is cleared before the notes are saved ----

def test_tick_does_not_clear_without_a_notes_file(monkeypatch, notes_file):
    # a conversation opened before the notes file existed has never written it
    monkeypatch.setenv("KANBAN_MAIN_FRESH_EVERY", "2")
    monkeypatch.setitem(tick._fresh, "ticks", 2)
    notes_file.unlink()
    se = FakeSe(state="idle")
    for _ in range(3):
        r, _ = go(se, summ(approved=1))
        assert r == ("tick sent (approved=1 running=0 free=4); "
                     "fresh start waits for kanban_data/main-agent-notes.md")
        assert "fresh start failed" not in r  # a wait, not an error
    assert not se.cleared
    # every one of those ticks asks the agent to write the file
    assert all(m[2].endswith(tick._read("save-notes-message.md")) for m in se.sent)
    notes_file.write_text("## Standing instructions\n")
    r, _ = go(se, summ(approved=1))
    assert r.startswith("fresh start + tick sent")
    assert len(se.cleared) == 1


def test_last_tick_before_a_fresh_start_asks_to_save_notes(monkeypatch):
    monkeypatch.setenv("KANBAN_MAIN_FRESH_EVERY", "3")
    se = FakeSe(state="idle")
    for _ in range(4):
        go(se, summ(approved=1))
    plain, ask = tick._read("tick-message.md"), tick._read("save-notes-message.md")
    assert [m[2] for m in se.sent] == [plain, plain, plain + "\n\n" + ask, _fresh_msg()]
    assert len(se.cleared) == 1


def test_fresh_zero_never_asks_to_save_notes(monkeypatch):
    monkeypatch.setenv("KANBAN_MAIN_FRESH_EVERY", "0")
    se = FakeSe(state="idle")
    go(se, summ(approved=1))
    assert se.sent[0][2] == tick._read("tick-message.md")


def test_notes_path_is_in_the_state_dir(monkeypatch, tmp_path):
    monkeypatch.undo()
    monkeypatch.setenv("KANBAN_AUTOPILOT_ROOT", str(tmp_path))
    assert tick._notes_path() == tmp_path / "kanban_data" / "main-agent-notes.md"
    assert str(tick._notes_path()).endswith(tick.NOTES)


def test_save_notes_message_is_self_contained(monkeypatch, tmp_path):
    # the conversation it reaches may have read an older brief: the message must carry the whole ask
    monkeypatch.setenv("KANBAN_AUTOPILOT_ROOT", str(tmp_path))
    ask = tick._read("save-notes-message.md")
    assert f"{tmp_path}/kanban_data/main-agent-notes.md" in ask and "{root}" not in ask
    assert "## Standing instructions" in ask and "## Open questions" in ask
    assert "MAIN_AGENT.md" in ask
    assert "main-agent-notes.md" in tick._read("tick-message.md")


def test_brief_keeps_standing_notes():
    brief = tick._read("MAIN_AGENT.md")
    first = tick._read("first-message.md")
    assert "kanban_data/main-agent-notes.md" in brief
    assert "main-agent-notes.md" in first
    assert "a /clear loses nothing" not in brief


# ------------------------------------------------------------ capacity check (T-360)

def cap_summ(free=2, projects=(("a", 3, 0, 2, None),)):
    """projects: (slug, approved, running, cap, problem)."""
    rows = [{"slug": s, "approved": a, "running": r, "cap": c, "problem": p} for s, a, r, c, p in projects]
    return lambda: {"projects": rows, "running_total": sum(r["running"] for r in rows), "free": free}


def check(se, summary):
    return tick.run_check(se=se, summary=summary, notify=lambda m: None)


def test_check_sends_a_tick_when_a_card_is_claimable():
    se = FakeSe(state="idle")
    assert check(se, cap_summ()).startswith("tick sent")
    assert len(se.sent) == 1


@pytest.mark.parametrize("summary", [
    cap_summ(free=0),                                    # every slot taken
    cap_summ(projects=(("a", 3, 2, 2, None),)),          # the project is at its own cap
    cap_summ(projects=(("a", 0, 0, 2, None),)),          # nothing Approved
    cap_summ(projects=(("a", 3, 0, 2, "no repo"),)),     # a project the autopilot cannot start on
])
def test_check_stays_quiet_when_nothing_is_claimable(summary):
    se = FakeSe(state="idle")
    assert check(se, summary).startswith("nothing to claim")
    assert not se.sent and not se.opened


def test_check_does_not_repeat_itself_while_nothing_changed():
    """kanban-main may choose not to claim: it is not prompted again every minute."""
    se = FakeSe(state="idle")
    check(se, cap_summ())
    assert check(se, cap_summ()).startswith("skip: kanban-main already told")
    assert len(se.sent) == 1


def test_check_tells_again_when_capacity_grows():
    """A raised cap, a released slot, a newly Approved card: each changes the picture."""
    se = FakeSe(state="idle")
    check(se, cap_summ(free=2))
    check(se, cap_summ(free=4))                                   # cap raised / slot released
    check(se, cap_summ(free=4, projects=(("a", 4, 0, 2, None),)))  # one more card Approved
    assert len(se.sent) == 3


def test_check_tells_again_after_a_full_spell():
    se = FakeSe(state="idle")
    check(se, cap_summ())
    check(se, cap_summ(free=0))  # all slots taken
    check(se, cap_summ())        # the same opening again is news
    assert len(se.sent) == 2


def test_check_retries_while_kanban_main_is_busy():
    se = FakeSe(state="working", phase="running")
    assert check(se, cap_summ()).startswith("skip: kanban-main is working")
    se.state, se.phase = "idle", None
    assert check(se, cap_summ()).startswith("tick sent")


def test_hourly_tick_counts_as_told():
    se = FakeSe(state="idle")
    go(se, cap_summ())
    assert check(se, cap_summ()).startswith("skip: kanban-main already told")
    assert len(se.sent) == 1


def test_check_opens_a_missing_kanban_main():
    se = FakeSe(state=None)
    assert check(se, cap_summ()).startswith("opened")
    assert se.opened and check(se, cap_summ()).startswith("skip: kanban-main already told")


def test_check_board_down():
    def boom():
        raise OSError("refused")
    assert check(FakeSe(state="idle"), boom).startswith("skip: board not reachable")



def test_check_sends_do_not_count_toward_the_fresh_start(monkeypatch):
    """A busy board sends many checks in an hour: they must not use up the hourly ticks' budget."""
    monkeypatch.setenv("KANBAN_MAIN_FRESH_EVERY", "3")
    se = FakeSe(state="idle")
    plain = tick._read("tick-message.md")
    for free in range(1, 11):
        assert check(se, cap_summ(free=free)).startswith("tick sent")
    assert not se.cleared and tick._fresh["ticks"] == 0
    assert [m[2] for m in se.sent] == [plain] * 10  # no save-notes ask either
    for _ in range(3):
        go(se, summ(approved=1))
    assert not se.cleared
    assert go(se, summ(approved=1))[0].startswith("fresh start + tick sent")


def test_check_never_starts_a_fresh_start(monkeypatch):
    monkeypatch.setitem(tick._fresh, "ticks", 6)
    se = FakeSe(state="idle")
    assert check(se, cap_summ()).startswith("tick sent")
    assert not se.cleared and se.sent[-1][2] == tick._read("tick-message.md")
    assert tick._fresh == {"ticks": 6, "cleared": False}
    assert go(se, summ(approved=1))[0].startswith("fresh start + tick sent")  # the hourly tick does


def test_check_delivers_an_owed_first_message(monkeypatch):
    """An hourly tick cleared the tab but could not send: the check sends the first message, no /clear."""
    monkeypatch.setitem(tick._fresh, "cleared", True)
    monkeypatch.setitem(tick._fresh, "ticks", 6)
    se = FakeSe(state="idle")
    assert check(se, cap_summ()).startswith("fresh start + tick sent")
    assert not se.cleared and se.sent[-1][2] == _fresh_msg()
    assert tick._fresh == {"ticks": 0, "cleared": False}
