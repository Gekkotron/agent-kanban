"""AutopilotRunner: off by default, tick/sync loops, pause, failures, manual tick."""
from __future__ import annotations

import asyncio
import time

import pytest

from kanban_store import Store
from kanban_ui.automation import rules as rules_mod
from kanban_ui.autopilot.runner import AutopilotBusy, AutopilotOff, AutopilotRunner


class Fakes:
    def __init__(self, tick_result="ticked", sync_result="synced 0 card(s)", tick_delay=0.0):
        self.ticks = 0
        self.syncs = 0
        self.tick_result = tick_result
        self.sync_result = sync_result
        self.tick_delay = tick_delay
        self.checks = 0
        self.check_result = "nothing to claim (free=0)"

    def tick(self, force=False):
        self.ticks += 1
        if self.tick_delay:
            time.sleep(self.tick_delay)
        if isinstance(self.tick_result, Exception):
            raise self.tick_result
        return self.tick_result

    def sync(self):
        self.syncs += 1
        return self.sync_result

    def check(self):
        self.checks += 1
        return self.check_result


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "k.db")


@pytest.fixture(autouse=True)
def unpaused():
    rules_mod._status["paused"] = False
    yield
    rules_mod._status["paused"] = False


def make(store, fakes, **kw):
    kw.setdefault("tick_every", 0.05)
    kw.setdefault("sync_every", 0.05)
    return AutopilotRunner(store, tick_fn=fakes.tick, sync_fn=fakes.sync, check_fn=fakes.check, **kw)


async def run_for(runner, seconds):
    task = asyncio.create_task(runner.run())
    await asyncio.sleep(seconds)
    runner.stop()
    await asyncio.wait_for(task, 2)


@pytest.mark.asyncio
async def test_runner_off_does_nothing(store):
    f = Fakes()
    r = make(store, f)
    await run_for(r, 0.3)
    assert f.ticks == 0 and f.syncs == 0
    assert r.status()["enabled"] is False
    assert r.status()["tick"]["last_at"] is None


@pytest.mark.asyncio
async def test_runner_on_ticks_at_start_and_syncs(store):
    store.update_settings(autopilot_enabled=1)
    f = Fakes()
    r = make(store, f)
    await run_for(r, 0.3)
    assert f.ticks >= 1 and f.syncs >= 2
    st = r.status()
    assert st["enabled"] is True
    assert st["tick"]["last_result"] == "ticked" and st["tick"]["last_error"] is None
    assert st["sync"]["last_at"] is not None and st["tick"]["running"] is False


@pytest.mark.asyncio
async def test_wake_runs_tick(store):
    f = Fakes()
    r = make(store, f, tick_every=3600.0)
    task = asyncio.create_task(r.run())
    await asyncio.sleep(0.2)
    assert f.ticks == 0
    store.update_settings(autopilot_enabled=1)
    r.wake()
    await asyncio.sleep(0.3)
    r.stop()
    await asyncio.wait_for(task, 2)
    assert f.ticks >= 1


@pytest.mark.asyncio
async def test_capacity_check_runs_every_sync_period(store):
    store.update_settings(autopilot_enabled=1)
    f = Fakes()
    r = make(store, f, tick_every=3600.0)
    await run_for(r, 0.3)
    assert f.checks >= 2 and f.ticks == 1
    assert r.status()["check"]["last_result"] == "nothing to claim (free=0)"


@pytest.mark.asyncio
async def test_capacity_check_off_and_paused(store):
    f = Fakes()
    await run_for(make(store, f), 0.2)
    assert f.checks == 0  # switch off
    store.update_settings(autopilot_enabled=1)
    rules_mod._status["paused"] = True
    r = make(store, f)
    await run_for(r, 0.2)
    assert f.checks == 0 and r.status()["check"]["last_result"] == "skip: automation paused"


@pytest.mark.asyncio
async def test_tick_and_check_never_overlap(store):
    """Both may message kanban-main: they hold one lock."""
    store.update_settings(autopilot_enabled=1)
    active, overlaps = [0], [0]

    def busy(result):
        def fn(force=False):
            active[0] += 1
            if active[0] > 1:
                overlaps[0] += 1
            time.sleep(0.03)
            active[0] -= 1
            return result
        return fn

    r = AutopilotRunner(store, tick_fn=busy("ticked"), sync_fn=lambda: "synced 0 card(s)",
                        check_fn=busy("checked"), tick_every=0.02, sync_every=0.02)
    await run_for(r, 0.4)
    assert overlaps[0] == 0
    assert r.status()["tick"]["last_result"] == "ticked" and r.status()["check"]["last_result"] == "checked"


@pytest.mark.asyncio
async def test_runner_paused_skips_tick_only(store):
    store.update_settings(autopilot_enabled=1)
    rules_mod._status["paused"] = True
    f = Fakes()
    r = make(store, f)
    await run_for(r, 0.3)
    assert f.ticks == 0 and f.syncs >= 2
    assert r.status()["tick"]["last_result"] == "skip: automation paused"


@pytest.mark.asyncio
async def test_runner_survives_failures(store):
    store.update_settings(autopilot_enabled=1)
    f = Fakes(tick_result=RuntimeError("boom"))
    r = make(store, f)
    await run_for(r, 0.3)
    st = r.status()
    assert st["tick"]["last_error"] and "boom" in st["tick"]["last_error"]
    assert st["tick"]["last_result"] == "error: boom"
    assert f.syncs >= 2


@pytest.mark.asyncio
async def test_error_and_unreachable_results_set_last_error_and_success_clears(store):
    store.update_settings(autopilot_enabled=1)
    f = Fakes(sync_result="skip: board or super.engineering not reachable (x)")
    r = make(store, f)
    await run_for(r, 0.2)
    assert r.status()["sync"]["last_error"]
    f.sync_result = "error: ValueError: no"
    r2 = make(store, f)
    await run_for(r2, 0.2)
    assert r2.status()["sync"]["last_error"] == "error: ValueError: no"
    f.sync_result = "skip: nothing to do"
    r3 = make(store, f)
    await run_for(r3, 0.2)
    assert r3.status()["sync"]["last_error"] is None


@pytest.mark.asyncio
async def test_tick_now_conflict(store):
    store.update_settings(autopilot_enabled=1)
    f = Fakes(tick_delay=0.4)
    r = make(store, f, tick_every=3600.0)
    task = asyncio.create_task(r.run())
    await asyncio.sleep(0.15)  # startup tick is now running
    assert r.status()["tick"]["running"] is True
    with pytest.raises(AutopilotBusy):
        await r.tick_now()
    r.stop()
    await asyncio.wait_for(task, 3)


@pytest.mark.asyncio
async def test_tick_now_off(store):
    r = make(store, Fakes())
    with pytest.raises(AutopilotOff):
        await r.tick_now()


@pytest.mark.asyncio
async def test_tick_now_runs_forced(store):
    store.update_settings(autopilot_enabled=1)
    f = Fakes(tick_result="ok now")
    r = make(store, f, tick_every=3600.0)
    assert await r.tick_now() == "ok now"
    assert r.status()["tick"]["last_result"] == "ok now"


@pytest.mark.asyncio
async def test_stale_wake_while_disabled_does_not_spin(store):
    f = Fakes()
    r = make(store, f, tick_every=3600.0, sync_every=3600.0)
    spins = 0
    orig = r._wake_or_stop

    async def counting():
        nonlocal spins
        spins += 1
        await orig()

    r._wake_or_stop = counting
    r.wake()  # switch is off: this wake is stale
    task = asyncio.create_task(r.run())
    await asyncio.sleep(0.3)
    r.stop()
    await asyncio.wait_for(task, 2)
    assert spins <= 3 and f.ticks == 0


@pytest.mark.asyncio
async def test_stop_before_run_returns_promptly(store):
    r = make(store, Fakes(), tick_every=3600.0, sync_every=3600.0)
    r.stop()
    await asyncio.wait_for(r.run(), 1)


@pytest.mark.asyncio
async def test_open_and_send_failures_set_last_error(store):
    store.update_settings(autopilot_enabled=1)
    r = make(store, Fakes(tick_result="open failed: boom"))
    await run_for(r, 0.2)
    assert r.status()["tick"]["last_error"] == "open failed: boom"
    r2 = make(store, Fakes(tick_result="send failed: boom"))
    await run_for(r2, 0.2)
    assert r2.status()["tick"]["last_error"] == "send failed: boom"


@pytest.mark.asyncio
async def test_open_and_send_failures_set_last_error(store):
    store.update_settings(autopilot_enabled=1)
    r = make(store, Fakes(tick_result="open failed: boom"))
    await run_for(r, 0.2)
    assert r.status()["tick"]["last_error"] == "open failed: boom"
    r2 = make(store, Fakes(tick_result="send failed: boom"))
    await run_for(r2, 0.2)
    assert r2.status()["tick"]["last_error"] == "send failed: boom"


class Sweeps:
    def __init__(self, error=None):
        self.calls = 0
        self.error = error

    async def __call__(self, store):
        self.calls += 1
        if self.error:
            raise self.error
        return []


@pytest.mark.asyncio
async def test_review_sweep_runs_every_sync_period_even_when_autopilot_off(store):
    """Auto-merge is its own opt-in: the GitHub CI sweep does not wait for the switch."""
    f, sweeps = Fakes(), Sweeps()
    r = make(store, f, review_fn=sweeps)
    await run_for(r, 0.3)
    assert f.syncs == 0 and sweeps.calls >= 2


@pytest.mark.asyncio
async def test_review_sweep_failure_does_not_stop_the_loop(store):
    sweeps = Sweeps(error=RuntimeError("boom"))
    r = make(store, Fakes(), review_fn=sweeps)
    await run_for(r, 0.3)
    assert sweeps.calls >= 2


@pytest.mark.asyncio
async def test_review_sweep_defaults_to_the_github_ci_sweep(store):
    from kanban_ui import review

    assert AutopilotRunner(store)._review_fn is review.sweep_github_ci


@pytest.mark.asyncio
async def test_failed_fresh_start_sets_last_error(store):
    store.update_settings(autopilot_enabled=1)
    res = "tick sent (approved=1 running=0 free=4); fresh start failed: boom"
    r = make(store, Fakes(tick_result=res))
    await run_for(r, 0.2)
    assert r.status()["tick"]["last_error"] == res


@pytest.mark.asyncio
async def test_stuck_fresh_start_sets_last_error(store):
    # a tab that takes no prompt after /clear must show on the board, not pass as a quiet skip
    store.update_settings(autopilot_enabled=1)
    res = "send failed: kanban-main takes no prompt after /clear (x; first: y)"
    r = make(store, Fakes(tick_result=res))
    await run_for(r, 0.2)
    assert r.status()["tick"]["last_error"] == res
