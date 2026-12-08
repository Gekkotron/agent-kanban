"""Background runner for the autopilot: hourly tick, one-minute sync and one-minute capacity
check, behind a switch.

All three are blocking (they shell out), so they run in worker threads. While the switch
(``autopilot_enabled`` setting) is off, none is ever called. The tick and the check both
message kanban-main, so they share one lock and never run at the same time.

On the same one-minute cadence, the auto-review sweep reads the GitHub CI of Testing
cards in Auto-merge projects (``kanban_ui.review.sweep_github_ci``), and every ten minutes
the Blocked cards the review blocked are settled (``sweep_blocked_reviews``: a merged PR
goes to Done, a transient Claude failure is retried). It runs whatever the switch says:
Auto-merge is a project's own opt-in, and the sweeps honour Pause themselves.
"""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import UTC, datetime
from typing import Any, Awaitable, Callable

from kanban_ui import live
from kanban_ui.automation import rules as rules_mod
from kanban_ui.autopilot.sync import run_sync
from kanban_ui.autopilot.tick import last_main, run_check, run_tick
from kanban_ui.review import review_sweep

log = logging.getLogger("kanban.autopilot")


class AutopilotBusy(Exception):
    """A tick is already running."""


class AutopilotOff(Exception):
    """The autopilot switch is off."""


def _blank() -> dict:
    return {"last_at": None, "last_result": None, "last_error": None, "running": False}


class AutopilotRunner:
    def __init__(self, store, *, tick_fn: Callable[..., str] = run_tick,
                 sync_fn: Callable[[], str] = run_sync,
                 check_fn: Callable[[], str] = run_check,
                 review_fn: Callable[[Any], Awaitable[Any]] = review_sweep,
                 tick_every: float = 3600.0, sync_every: float = 60.0) -> None:
        self._store = store
        self._tick_fn = tick_fn
        self._sync_fn = sync_fn
        self._check_fn = check_fn
        self._review_fn = review_fn
        self._tick_every = tick_every
        self._sync_every = sync_every
        self._stopped = False
        self._wake_evt = asyncio.Event()
        self._stop_evt = asyncio.Event()
        self._st = {"tick": _blank(), "sync": _blank(), "check": _blank()}
        self._send_lock: asyncio.Lock | None = None  # made on the running loop (see _lock)

    # ------------------------------------------------------------------ public

    def enabled(self) -> bool:
        return bool(self._store.get_settings().get("autopilot_enabled"))

    def status(self) -> dict:
        return {"enabled": self.enabled(),
                "tick": dict(self._st["tick"]), "sync": dict(self._st["sync"]),
                "check": dict(self._st["check"]),
                "main": last_main()}

    def stop(self) -> None:
        self._stopped = True
        self._stop_evt.set()

    def wake(self) -> None:
        """The switch just turned on: run a tick soon."""
        self._wake_evt.set()
        live.publish({"type": "autopilot"})

    async def tick_now(self) -> str:
        if not self.enabled():
            raise AutopilotOff("autopilot is off")
        if self._st["tick"]["running"]:
            raise AutopilotBusy("a tick is already running")
        async with self._lock():
            return await self._run("tick", lambda: self._tick_fn(force=True))

    async def run(self) -> None:
        await asyncio.gather(self._loop("tick", self._tick_every),
                             self._loop("sync", self._sync_every),
                             self._loop("check", self._sync_every),
                             self._review_loop())

    # ----------------------------------------------------------------- internal

    async def _loop(self, kind: str, every: float) -> None:
        next_due = 0.0
        poll = min(0.5, every)
        while not self._stopped:
            try:
                if not self.enabled():
                    next_due = 0.0  # on the next enable, run right away
                    if kind == "tick":
                        self._wake_evt.clear()  # a stale wake must not spin the loop
                else:
                    now = time.time()
                    woke = kind == "tick" and self._wake_evt.is_set()
                    if now >= next_due or woke:
                        if kind == "tick":
                            self._wake_evt.clear()
                        if kind != "sync" and rules_mod._status.get("paused"):
                            self._record(kind, "skip: automation paused", None)
                        elif self._st[kind]["running"]:
                            pass  # a manual tick is on it: no second one queued behind it
                        elif kind == "sync":
                            await self._run(kind, self._sync_fn)
                        else:
                            async with self._lock():
                                fn = self._tick_fn if kind == "tick" else self._check_fn
                                await self._run(kind, fn)
                        next_due = time.time() + every
            except Exception as e:  # noqa: BLE001 - the loop must never die
                log.warning("autopilot %s loop: %s", kind, e)
            try:
                if kind == "tick":
                    await asyncio.wait_for(self._wake_or_stop(), poll)
                else:
                    await asyncio.wait_for(self._stop_evt.wait(), poll)
            except asyncio.TimeoutError:
                pass

    async def _review_loop(self) -> None:
        """The auto-review sweep, every sync period, switch on or off. It runs on the
        event loop (it starts review jobs) and moves its ``gh`` calls to a thread."""
        while not self._stopped:
            try:
                await self._review_fn(self._store)
            except Exception as e:  # noqa: BLE001 - the loop must never die
                log.warning("autopilot review sweep: %s", e)
            try:
                await asyncio.wait_for(self._stop_evt.wait(), self._sync_every)
            except asyncio.TimeoutError:
                pass

    def _lock(self) -> asyncio.Lock:
        """The lock the tick and the check hold while they may message kanban-main."""
        if self._send_lock is None:
            self._send_lock = asyncio.Lock()
        return self._send_lock

    async def _wake_or_stop(self) -> None:
        waiters = [asyncio.ensure_future(self._wake_evt.wait()),
                   asyncio.ensure_future(self._stop_evt.wait())]
        try:
            await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for w in waiters:
                w.cancel()

    async def _run(self, kind: str, fn: Callable[[], str]) -> str:
        self._st[kind]["running"] = True
        try:
            result = await asyncio.to_thread(fn)
        except Exception as e:  # noqa: BLE001
            msg = f"error: {e}"
            log.warning("autopilot %s raised: %s", kind, e)
            self._record(kind, msg, msg)
            return msg
        finally:
            self._st[kind]["running"] = False
        err = None
        if (result.startswith("error:") or (result.startswith("skip:") and "not reachable" in result)
                or result.startswith(("open failed", "send failed")) or "fresh start failed" in result):
            err = result
            log.warning("autopilot %s: %s", kind, result)
        else:
            log.info("autopilot %s: %s", kind, result)
        self._record(kind, result, err)
        return result

    def _record(self, kind: str, result: str, error: str | None) -> None:
        st = self._st[kind]
        st["last_at"] = datetime.now(UTC).isoformat(timespec="seconds")
        st["last_result"] = result
        st["last_error"] = error
        live.publish({"type": "autopilot"})
