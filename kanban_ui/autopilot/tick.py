"""The tick: wake the kanban main agent when there is work, open it when it is missing.

Two callers. The hourly tick (``run_tick``) always messages an idle kanban-main. The capacity check
(``run_check``, every sync period) reads caps, running workers and Approved cards without any model
call, and runs the same path only when a card is claimable (a free slot overall and a project with
Approved cards under its own cap) and that picture changed since kanban-main was last told. So a
raised cap, a released slot or a newly Approved card is picked up within a minute, and a kanban-main
that chose not to claim is not prompted again every minute. Only the hourly tick counts toward the
fresh start below and starts one: a busy board can send many checks in an hour.

Port of Kanban/bin/kanban-tick.sh steps 1-2. No lock (the runner prevents overlap) and no startup wait.

Fresh start: kanban-main's conversation would otherwise grow all day (every tick, worker report and
reply stays in it). Once it has had ``config.fresh_every()`` ticks, the next tick that finds it idle
types ``/clear`` in its tab (a terminal tab, so ``se chat clear`` does not apply) and sends the first
message with the tick. Its memory is the board, the state files and kanban_data/main-agent-notes.md.

Two guards. The last tick of a conversation also asks the agent to save its notes, and nothing is
cleared until the notes file exists: a conversation that never wrote it (one opened before this
feature) keeps its standing instructions. And ``/clear`` starts no provider turn, so se may keep
answering ``prompt_pending`` after it: the tick waits for that delivery to end, abandons it if it is
still held, and remembers that a cleared conversation is owed its first message instead of clearing
again.
"""
from __future__ import annotations

import json
import logging
import subprocess
import time
from collections.abc import Callable

from kanban_ui.autopilot import config, slots, sync

log = logging.getLogger("kanban.autopilot")

_main: dict = {"state": None, "at": None}
# ticks: hourly ticks sent to kanban-main's current conversation (capacity-check sends do not count);
# the board starting counts as a fresh start.
# cleared: /clear went through but the new conversation has not had its first message yet.
_fresh: dict = {"ticks": 0, "cleared": False}
# what kanban-main could claim when it was last sent a tick (see _claim_signature); None: nothing
_told: dict = {"sig": None}
# se gives up on a turn start after 10 s (prompt_stalled); must stay under sync.TIMEOUT
CLEAR_WAIT_MS = 15000


def last_main() -> dict:
    """The kanban-main state the last tick saw (None until a tick asked super.engineering)."""
    return dict(_main)


class SeError(RuntimeError):
    """A failed `se` call; `codes` holds the error codes its JSON answer named (e.g. prompt_pending)."""

    def __init__(self, msg: str, codes: tuple[str, ...] = ()):
        super().__init__(msg)
        self.codes = codes


def _se_errors(*outputs: str) -> list[tuple[str, str]]:
    """(code, message) pairs from an `se --output json` failure: a top-level error or per-target ones."""
    for out in outputs:
        try:
            data = json.loads(out)
        except ValueError:
            continue
        if not isinstance(data, dict):
            continue
        found = [data["error"]] if isinstance(data.get("error"), dict) else []
        targets = (data.get("response") or {}).get("targets") or []
        found += [t["error"] for t in targets if isinstance(t, dict) and isinstance(t.get("error"), dict)]
        errs = [(str(e.get("code") or "error"), str(e.get("message") or "")) for e in found]
        if errs:
            return errs
    return []


class TickSe:
    """super.engineering CLI calls the tick needs. Any failure raises SeError."""

    def _run(self, *args: str) -> str:
        try:
            p = subprocess.run([config.se_bin(), *args], capture_output=True, text=True,
                               timeout=sync.TIMEOUT, env=config.subprocess_env())
        except (OSError, subprocess.SubprocessError) as e:
            raise SeError(f"se {' '.join(args[:2])} failed: {e}") from e
        if p.returncode != 0:
            errs = _se_errors(p.stdout, p.stderr)
            detail = "; ".join(f"{c}: {m}" if m else c for c, m in errs) or (p.stderr or p.stdout)[:200]
            raise SeError(f"se {' '.join(args[:2])} failed ({p.returncode}): {detail}",
                          tuple(c for c, _ in errs))
        return p.stdout

    def agent_state(self, worktree: str, label: str) -> tuple[str, str | None] | None:
        """(state, phase) of the agent with that label, None when there is none.

        `state` stays "working" while the agent waits on agents it launched; `phase` says
        whether its own turn is running or it sits idle.
        """
        out = self._run("agents", "list", "--worktree", worktree, "--output", "json")
        try:
            data = json.loads(out)
        except ValueError as e:
            raise RuntimeError("se gave no JSON") from e
        agents = ((data or {}).get("response") or {}).get("agents") or []
        for a in agents:
            if a.get("label") == label:
                return a.get("state") or "unknown", a.get("phase") or None
        return None

    def open_tab(self, worktree: str, label: str, prompt: str) -> None:
        # no --prefill: the first message is submitted on launch, so the agent starts without a keypress
        self._run("layout", "run", "tabs", "--worktree", worktree, "--standalone", "--provider", "claude",
                  "--label", label, "--prompt", prompt, "--output", "json")

    def send(self, worktree: str, label: str, prompt: str) -> None:
        self._run("agent", "send", "--worktree", worktree, "--to", f"label:{label}",
                  "--prompt", prompt, "--output", "json")

    def clear(self, worktree: str, label: str) -> None:
        """Type /clear in the agent's terminal tab: a new conversation in place, the old one kept in history.

        /clear is a local command: no provider turn starts, so se keeps the send in "prompt delivery"
        until it gives up (prompt_stalled, ~10 s) and answers prompt_pending to sends meanwhile. Wait
        for that to end, whichever way: idle and prompt_stalled both mean the tab takes a prompt again.
        """
        self.send(worktree, label, "/clear")
        try:
            self._run("agent", "wait", "--worktree", worktree, "--to", f"label:{label}", "--idle",
                      "--timeout-ms", str(CLEAR_WAIT_MS), "--output", "json")
        except SeError as e:
            log.info("autopilot tick: wait after /clear ended with: %s", e)

    def abandon(self, worktree: str, label: str) -> None:
        """Drop a delivery se still holds for the tab (what `se instructions orchestration` says to do)."""
        self._run("agent", "interrupt", "--worktree", worktree, "--to", f"label:{label}", "--output", "json")


def _notify(msg: str) -> None:
    try:
        subprocess.run(["osascript", "-e", f'display notification "{msg}" with title "Kanban"'],
                       capture_output=True, timeout=sync.TIMEOUT, env=config.subprocess_env())
    except (OSError, subprocess.SubprocessError):
        pass


def _read(name: str) -> str:
    text = config.brief_path(name).read_text()
    return text.replace("{root}", str(config.root())).replace("{board}", config.board_url())


NOTES = "kanban_data/main-agent-notes.md"


def _notes_path():
    return config.state_dir() / "main-agent-notes.md"


def _claim_signature(info: dict) -> tuple | None:
    """What kanban-main could claim now, or None: the free slots, plus approved/running/cap of each
    project it can start on that has Approved cards and room under its own cap."""
    free = info.get("free", 0)
    rows = tuple((p.get("slug"), p.get("approved", 0), p.get("running", 0), p.get("cap", 0))
                 for p in info.get("projects", [])
                 if not p.get("problem") and p.get("approved", 0) > 0
                 and p.get("running", 0) < p.get("cap", 0))
    return (free, rows) if free > 0 and rows else None


def _decide(force, se, summary, notify, counts_toward_fresh: bool = True) -> str:
    """`counts_toward_fresh` is False for the capacity check: its sends neither use up the fresh-start
    budget nor clear the conversation, they only deliver a first message an earlier tick still owes."""
    try:
        info = summary()
    except Exception as e:
        return f"skip: board not reachable ({e})"
    ok = [p for p in info.get("projects", []) if not p.get("problem")]
    approved = sum(p.get("approved", 0) for p in ok)
    running = info.get("running_total", 0)
    free = info.get("free", 0)
    if not force and approved == 0 and running == 0:
        return "skip: nothing to do (approved=0 running=0)"
    root = str(config.root())
    try:
        found = se.agent_state(root, config.LABEL)
    except Exception as e:
        return f"skip: super.engineering not reachable ({e})"
    state, phase = found if found is not None else (None, None)
    if phase == "idle":
        state = "idle"  # its turn is over, even if se still counts agents it launched as working
    _main.update(state=state if state is not None else "missing",
                 at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
    if state is None:
        try:
            se.open_tab(root, config.LABEL, _read("first-message.md"))
        except Exception as e:
            return f"open failed: {e}"
        _fresh.update(ticks=0, cleared=False)
        _told["sig"] = _claim_signature(info)
        notify(f"{config.LABEL} started ({approved} approved cards).")
        return f"opened {config.LABEL} (approved={approved})"
    if state == "idle":
        counts = f"(approved={approved} running={running} free={free})"
        every = config.fresh_every()
        cleared = _fresh["cleared"]  # an earlier tick cleared the tab but could not send: no second /clear
        due = counts_toward_fresh and not cleared and every > 0 and _fresh["ticks"] >= every
        note = ""
        if due and not _notes_path().exists():
            # the conversation never saved its notes (it predates the notes file, or ignored the ask):
            # clearing it would lose the human's standing instructions. Ask again, clear once it exists.
            due, note = False, f"; fresh start waits for {NOTES}"
        msg = _read("tick-message.md")
        try:
            if due:
                try:
                    se.clear(root, config.LABEL)
                except Exception as e:
                    if "prompt_pending" in getattr(e, "codes", ()):
                        raise
                    due, note = False, f"; fresh start failed: {e}"  # keep the old conversation; try next tick
                else:
                    cleared = _fresh["cleared"] = True
            if cleared:
                msg = _read("first-message.md") + "\n\n" + msg
            if counts_toward_fresh:
                ticks = 1 if cleared else _fresh["ticks"] + 1
            else:
                ticks = 0 if cleared else _fresh["ticks"]
            if counts_toward_fresh and every > 0 and ticks >= every:
                msg += "\n\n" + _read("save-notes-message.md")  # this conversation's last tick
            try:
                se.send(root, config.LABEL, msg)
            except Exception as e:
                if not cleared or "prompt_pending" not in getattr(e, "codes", ()):
                    raise
                # se still holds the /clear it delivered (no turn ever starts for it): Enter would do
                # nothing, so drop that delivery and send again
                try:
                    se.abandon(root, config.LABEL)
                    se.send(root, config.LABEL, msg)
                except Exception as e2:
                    return f"send failed: {config.LABEL} takes no prompt after /clear ({e2}; first: {e})"
        except Exception as e:
            if "prompt_pending" in getattr(e, "codes", ()):
                # a held prompt (a stalled paste, or a tab an older build opened with --prefill) waits for
                # Enter: a human step, not an error
                notify(f"Press Enter in the {config.LABEL} tab: a prompt is waiting there.")
                return f"skip: {config.LABEL} has a prompt waiting, press Enter in its tab"
            return f"send failed: {e}"
        _fresh.update(ticks=ticks, cleared=False)
        _told["sig"] = _claim_signature(info)
        if cleared:
            return f"fresh start + tick sent {counts}"
        return f"tick sent {counts}{note}"
    return f"skip: {config.LABEL} is {state}" + (f" ({phase})" if phase else "")


def run_tick(force: bool = False, *, se: TickSe | None = None,
             summary: Callable[[], dict] | None = None,
             notify: Callable[[str], None] | None = None) -> str:
    return _decide(force, se or TickSe(), summary or slots.summary, notify or _notify)


def run_check(*, se: TickSe | None = None, summary: Callable[[], dict] | None = None,
              notify: Callable[[str], None] | None = None) -> str:
    """The capacity check: send a tick only when a card is claimable and that changed since the last
    tick reached kanban-main. No model call unless it sends."""
    try:
        info = (summary or slots.summary)()
    except Exception as e:
        return f"skip: board not reachable ({e})"
    sig = _claim_signature(info)
    if sig is None:
        _told["sig"] = None  # the next opening is news, even if it matches an older one
        return f"nothing to claim (free={info.get('free', 0)})"
    if sig == _told["sig"]:
        return f"skip: kanban-main already told (free={sig[0]})"
    return _decide(False, se or TickSe(), lambda: info, notify or _notify, counts_toward_fresh=False)
