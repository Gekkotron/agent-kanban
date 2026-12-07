"""The hourly tick: wake the kanban main agent when there is work, open it when it is missing.

Port of Kanban/bin/kanban-tick.sh steps 1-2. No lock (the runner prevents overlap) and no startup wait.

Fresh start: kanban-main's conversation would otherwise grow all day (every tick, worker report and
reply stays in it). Once it has had ``config.fresh_every()`` ticks, the next tick that finds it idle
types ``/clear`` in its tab (a terminal tab, so ``se chat clear`` does not apply) and sends the first
message with the tick. Its memory is the board, the state files and kanban_data/main-agent-notes.md.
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
# ticks sent to kanban-main's current conversation; the board starting counts as a fresh start
_fresh: dict = {"ticks": 0}
CLEAR_SETTLE = 3.0  # seconds for the tab to start its new conversation after /clear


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
        """Type /clear in the agent's terminal tab: a new conversation in place, the old one kept in history."""
        self.send(worktree, label, "/clear")
        time.sleep(CLEAR_SETTLE)


def _notify(msg: str) -> None:
    try:
        subprocess.run(["osascript", "-e", f'display notification "{msg}" with title "Kanban"'],
                       capture_output=True, timeout=sync.TIMEOUT, env=config.subprocess_env())
    except (OSError, subprocess.SubprocessError):
        pass


def _read(name: str) -> str:
    text = config.brief_path(name).read_text()
    return text.replace("{root}", str(config.root())).replace("{board}", config.board_url())


def _decide(force, se, summary, notify) -> str:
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
        _fresh["ticks"] = 0
        notify(f"{config.LABEL} started ({approved} approved cards).")
        return f"opened {config.LABEL} (approved={approved})"
    if state == "idle":
        counts = f"(approved={approved} running={running} free={free})"
        every = config.fresh_every()
        fresh, fresh_err = every > 0 and _fresh["ticks"] >= every, None
        msg = _read("tick-message.md")
        try:
            if fresh:
                try:
                    se.clear(root, config.LABEL)
                except Exception as e:
                    if "prompt_pending" in getattr(e, "codes", ()):
                        raise
                    fresh, fresh_err = False, e  # keep the old conversation; try again next tick
                else:
                    msg = _read("first-message.md") + "\n\n" + msg
            se.send(root, config.LABEL, msg)
        except Exception as e:
            if "prompt_pending" in getattr(e, "codes", ()):
                # a held prompt (a stalled paste, or a tab an older build opened with --prefill) waits for
                # Enter: a human step, not an error
                notify(f"Press Enter in the {config.LABEL} tab: a prompt is waiting there.")
                return f"skip: {config.LABEL} has a prompt waiting, press Enter in its tab"
            return f"send failed: {e}"
        _fresh["ticks"] = 1 if fresh else _fresh["ticks"] + 1
        if fresh:
            return f"fresh start + tick sent {counts}"
        return f"tick sent {counts}" + (f"; fresh start failed: {fresh_err}" if fresh_err else "")
    return f"skip: {config.LABEL} is {state}" + (f" ({phase})" if phase else "")


def run_tick(force: bool = False, *, se: TickSe | None = None,
             summary: Callable[[], dict] | None = None,
             notify: Callable[[str], None] | None = None) -> str:
    return _decide(force, se or TickSe(), summary or slots.summary, notify or _notify)
