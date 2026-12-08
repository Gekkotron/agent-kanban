"""POST /api/tasks/{id}/review and the built-in review job."""
from __future__ import annotations

import itertools
import os
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from kanban_ui import main, review
from kanban_ui.automation import rules as rules_mod
from kanban_ui.review import AUTO_KEY, REVIEW_KEY, review_rule

from .conftest import wait_until


@pytest.fixture(scope="module")
def client():
    with TestClient(main.app) as c:
        if main._store.get_project("rv") is None:
            main._store.create_project("rv", "RV")
        yield c


@pytest.fixture
def started(monkeypatch):
    """Record jobs instead of spawning; recorded jobs count as running."""
    jobs: list[dict] = []

    def fake_start(self, job):
        jobs.append(job)
        self._running[(job["key"], job["task_id"])] = {**job, "pid": None, "started_at": "now"}

    monkeypatch.setattr(rules_mod.CommandRunner, "_start", fake_start)
    yield jobs
    for k in [k for k in rules_mod._commands._running if k[0] == REVIEW_KEY]:
        rules_mod._commands._running.pop(k)
    rules_mod._commands._queues.pop(REVIEW_KEY, None)
    for row in main._store.list_command_jobs():
        if row["rule_key"] == REVIEW_KEY:
            main._store.delete_command_job(REVIEW_KEY, row["task_id"])


def _card(status="testing", pr=True):
    t = main._store.create_task("review me", project_id="rv", status=status)
    if pr:
        main._store.set_agent_status(t.id, state="working", source="test", pr_url="https://github.com/o/r/pull/1")
    return t


def test_review_refused_outside_testing(client, started):
    t = _card("approved")
    r = client.post(f"/api/tasks/{t.id}/review")
    assert r.status_code == 409 and "testing" in r.json()["detail"]
    assert started == []


def test_review_refused_without_pr(client, started):
    t = _card(pr=False)
    r = client.post(f"/api/tasks/{t.id}/review")
    assert r.status_code == 409 and "PR" in r.json()["detail"]


def test_review_unknown_card(client, started):
    assert client.post("/api/tasks/nope/review").status_code == 404


def test_review_submits_job(client, started):
    t = _card()
    r = client.post(f"/api/tasks/{t.id}/review")
    assert r.status_code == 200 and r.json()["ok"] is True
    assert [j["key"] for j in started] == [REVIEW_KEY]
    assert started[0]["args"][-2:] == [t.id, "button"]
    board = client.get("/api/board", params={"project": "rv"}).json()
    card = next(c for col in board["tasks"].values() for c in col if c["id"] == t.id)
    assert card["running"] == ["review"]


def test_review_uses_pr_link(client, started):
    t = main._store.create_task("linked", project_id="rv", status="testing")
    main._store.add_link(t.id, "pr", "https://github.com/o/r/pull/2")
    assert client.post(f"/api/tasks/{t.id}/review").status_code == 200


def test_review_refused_when_already_running(client, started):
    t = _card()
    assert client.post(f"/api/tasks/{t.id}/review").status_code == 200
    r = client.post(f"/api/tasks/{t.id}/review")
    assert r.status_code == 409 and "already" in r.json()["detail"]
    assert len(started) == 1


def test_restore_keeps_review_jobs(started):
    store = main._store
    t = _card()
    store.save_command_job(REVIEW_KEY, t.id, state="queued", rule_name="review",
                           ctx={"task_id": t.id, "mode": "button",
                                "project_id": "rv", "title": "x"})
    runner = rules_mod.CommandRunner()
    runner.restore(store, [])
    assert runner.orphans == []
    assert [j["key"] for j in started] == [REVIEW_KEY]


def test_restore_honours_stored_max_reviewers(started):
    store = main._store
    store.update_settings(max_reviewers=2)
    try:
        ts = [_card(), _card()]
        for t in ts:
            store.save_command_job(REVIEW_KEY, t.id, state="queued", rule_name="review",
                                   ctx={"task_id": t.id, "mode": "button",
                                        "project_id": "rv", "title": "x"})
        runner = rules_mod.CommandRunner()
        runner.restore(store, [])
        assert sorted(j["task_id"] for j in started) == sorted(t.id for t in ts)
    finally:
        store.update_settings(max_reviewers=1)


def test_review_rule_shape():
    rule = review_rule()
    assert rule["id"] == REVIEW_KEY and rule["name"] == "review"
    assert rule["action"]["args"][-2:] == ["{task_id}", "{mode}"]
    assert rule["action"]["log_file"].endswith("review.log")


def test_review_real_start_path(client, monkeypatch):
    """Unmocked _start (needs the event loop); only the process body is stubbed."""
    async def fake_run(self, job):
        return None

    monkeypatch.setattr(rules_mod.CommandRunner, "_run", fake_run)
    t = _card()
    try:
        r = client.post(f"/api/tasks/{t.id}/review")
        assert r.status_code == 200
        assert main._store.command_runs(REVIEW_KEY, t.id) == 1
    finally:
        rules_mod._commands._running.pop((REVIEW_KEY, t.id), None)


# ---- auto-merge trigger ----------------------------------------------------

_pids = itertools.count()
PR = "https://github.com/o/r/pull/9"


@pytest.fixture
def auto_project(client):
    pid = f"rva{next(_pids)}"
    main._store.create_project(pid, pid.upper())
    main._store.update_project(pid, auto_merge=True)
    return pid


def _auto_card(pid, status="testing"):
    return main._store.create_task("auto me", project_id=pid, status=status)


def _put_status(client, task_id, ci="success", pr=PR):
    r = client.put(f"/api/tasks/{task_id}/agent-status",
                   json={"state": "working", "pr_url": pr, "ci": ci})
    assert r.status_code == 200, r.text


def _finish(started):
    for k in [k for k in rules_mod._commands._running if k[0] == REVIEW_KEY]:
        rules_mod._commands._running.pop(k)
    started.clear()


def test_auto_fires_on_ci_success(client, started, auto_project):
    t = _auto_card(auto_project)
    _put_status(client, t.id, ci="pending")
    assert started == []
    _put_status(client, t.id)
    assert [j["key"] for j in started] == [REVIEW_KEY]
    assert started[0]["args"][-2:] == [t.id, "auto"]


def test_auto_fires_once_per_stay(client, started, auto_project):
    t = _auto_card(auto_project)
    _put_status(client, t.id)
    assert len(started) == 1
    _finish(started)
    _put_status(client, t.id)
    assert started == []
    time.sleep(1.1)  # moved_at has one-second resolution
    main._store.move_task(t.id, "in_progress", actor="test")
    main._store.move_task(t.id, "testing", actor="test")
    _put_status(client, t.id)
    assert len(started) == 1


@pytest.mark.parametrize("case", ["off", "paused", "pending", "none"])
def test_auto_not_when_off_paused_or_not_green(client, started, auto_project, case):
    t = _auto_card(auto_project)
    ci = case if case in ("pending", "none") else "success"
    if case == "off":
        main._store.update_project(auto_project, auto_merge=False)
    rules_file = Path(os.environ["KANBAN_RULES_FILE"])
    if case == "paused":
        client.post("/api/automation/pause", json={"paused": True})
    try:
        _put_status(client, t.id, ci=ci)
        # let the event feed drain while the flag is still set
        assert wait_until(lambda: main._feed.cursor == main._store.max_history_id())
    finally:
        rules_file.unlink(missing_ok=True)
        rules_mod._status["paused"] = False
    assert started == []


def test_auto_on_move_into_testing(client, started, auto_project):
    t = _auto_card(auto_project, status="in_progress")
    _put_status(client, t.id)
    assert started == []
    main._store.move_task(t.id, "testing", actor="test")
    assert wait_until(lambda: len(started) == 1)
    assert started[0]["args"][-2:] == [t.id, "auto"]


def test_enabling_auto_picks_up_ready_cards(client, started, auto_project):
    main._store.update_project(auto_project, auto_merge=False)
    a, b = _auto_card(auto_project), _auto_card(auto_project)
    for t in (a, b):
        _put_status(client, t.id)
    assert started == []
    r = client.patch(f"/api/projects/{auto_project}", json={"auto_merge": True})
    assert r.status_code == 200
    # the concurrency cap queues the second job: one started, one persisted
    queued = [j["task_id"] for j in main._store.list_command_jobs()
              if j["rule_key"] == REVIEW_KEY and j["state"] == "queued"]
    assert sorted([j["task_id"] for j in started] + queued) == sorted([a.id, b.id])


def test_auto_real_start_path(client, monkeypatch, auto_project):
    """Unmocked _start from the async handlers; only the process body is stubbed."""
    async def fake_run(self, job):
        return None

    monkeypatch.setattr(rules_mod.CommandRunner, "_run", fake_run)
    t = _auto_card(auto_project)
    try:
        _put_status(client, t.id)
        assert main._store.command_runs(REVIEW_KEY, t.id) == 1
    finally:
        rules_mod._commands._running.pop((REVIEW_KEY, t.id), None)


def test_auto_needs_a_pr(client, started, auto_project):
    t = _auto_card(auto_project)
    r = client.put(f"/api/tasks/{t.id}/agent-status", json={"state": "working", "ci": "success"})
    assert r.status_code == 200
    assert started == []
    assert main._store.rule_last_fired("builtin:review-auto", t.id, t.moved_at) is None
    _put_status(client, t.id)
    assert len(started) == 1


def test_queued_review_is_visible_on_board(client, started):
    """With one reviewer slot, a second review waits — and the card says so."""
    first, second = _card(), _card()
    assert client.post(f"/api/tasks/{first.id}/review").status_code == 200
    r = client.post(f"/api/tasks/{second.id}/review")
    assert r.status_code == 200
    assert r.json()["queued"] == {"rule": "review", "position": 1}
    assert "queued" in r.json()["result"].lower()
    board = client.get("/api/board", params={"project": "rv"}).json()
    cards = {c["id"]: c for col in board["tasks"].values() for c in col}
    assert cards[first.id]["running"] == ["review"] and cards[first.id]["queued"] == []
    assert cards[second.id]["running"] == []
    assert cards[second.id]["queued"] == [{"rule": "review", "position": 1}]


# ---- live reviewer limit ---------------------------------------------------

@pytest.fixture
def reviewers_reset():
    yield
    main._store.update_settings(max_reviewers=1)
    rules_mod._commands._limits[REVIEW_KEY] = 1


def _queued(task_id):
    return rules_mod._commands._is_queued(REVIEW_KEY, task_id)


def test_review_rule_uses_stored_limit(reviewers_reset):
    main._store.update_settings(max_reviewers=3)
    assert review_rule(main._store)["action"]["max_concurrent"] == 3


def test_raising_max_reviewers_drains_queue(client, started, reviewers_reset):
    a, b = _card(), _card()
    assert client.post(f"/api/tasks/{a.id}/review").status_code == 200
    assert client.post(f"/api/tasks/{b.id}/review").status_code == 200
    assert _queued(b.id) and not _queued(a.id)
    assert client.patch("/api/settings", json={"max_reviewers": 2}).status_code == 200
    board = client.get("/api/board", params={"project": "rv"}).json()
    cards = {c["id"]: c for col in board["tasks"].values() for c in col}
    assert cards[a.id]["running"] == ["review"] and cards[b.id]["running"] == ["review"]
    assert not _queued(a.id) and not _queued(b.id)


def test_lowering_max_reviewers_keeps_running(client, started, reviewers_reset):
    main._store.update_settings(max_reviewers=2)
    a, b, c = _card(), _card(), _card()
    for t in (a, b):
        assert client.post(f"/api/tasks/{t.id}/review").status_code == 200
    assert client.patch("/api/settings", json={"max_reviewers": 1}).status_code == 200
    assert client.post(f"/api/tasks/{c.id}/review").status_code == 200
    assert (REVIEW_KEY, a.id) in rules_mod._commands._running
    assert (REVIEW_KEY, b.id) in rules_mod._commands._running
    assert _queued(c.id)


# ---- auto review from GitHub's CI (no worker status) ----------------------

_prs = itertools.count(100)
_CHECKS = {
    "success": [{"name": "test", "state": "SUCCESS", "bucket": "pass"},
                {"name": "lint", "state": "SKIPPED", "bucket": "skipping"}],
    "failure": [{"name": "test", "state": "FAILURE", "bucket": "fail"},
                {"name": "lint", "state": "SUCCESS", "bucket": "pass"}],
    "pending": [{"name": "test", "state": "IN_PROGRESS", "bucket": "pending"},
                {"name": "lint", "state": "SUCCESS", "bucket": "pass"}],
    "none": [],
}


class _FakeGh:
    """Stands in for adapters.Gh: only ``checks(url)``, answered per PR URL."""

    def __init__(self, github):
        self.github = github

    def checks(self, url):
        self.github.asked.append(url)
        ci = self.github.ci.get(url, "none")
        if ci == "error":
            raise RuntimeError("gh pr checks failed (rc=1): network exploded")
        return _CHECKS[ci]

    def pr(self, url):
        self.github.viewed.append(url)
        state = self.github.state.get(url, "OPEN")
        if state == "error":
            raise RuntimeError("gh pr view failed (rc=1): network exploded")
        return {"number": int(url.rsplit("/", 1)[1]), "state": state}


@pytest.fixture
def github(monkeypatch):
    """Fake GitHub: ``github.ci[url] = "success" | "failure" | "pending" | "none" | "error"``,
    ``github.state[url] = "OPEN" | "MERGED" | "CLOSED" | "error"`` (default OPEN)."""
    from types import SimpleNamespace

    gh = SimpleNamespace(ci={}, asked=[], state={}, viewed=[])
    monkeypatch.setattr(review, "_github_client", lambda: _FakeGh(gh))
    return gh


def _pr_card(pid, status="testing"):
    url = f"https://github.com/o/r/pull/{next(_prs)}"
    t = main._store.create_task("pr link only", project_id=pid, status=status,
                                links=[{"type": "pr", "value": url}])
    return t, url


def _sweep(client, only=None):
    return client.portal.call(review.sweep_github_ci, main._store, only)


def _mine(started, t):
    return [j for j in started if j["task_id"] == t.id]


def test_github_green_starts_auto_review_without_worker_status(client, started, github, auto_project):
    t, url = _pr_card(auto_project)
    github.ci[url] = "success"
    assert t.id in _sweep(client)
    assert [j["args"][-2:] for j in _mine(started, t)] == [[t.id, "auto"]]
    assert main._store.get_agent_status(t.id) is None
    assert main._store.rule_last_fired(AUTO_KEY, t.id, t.moved_at) is not None


@pytest.mark.parametrize("ci", ["failure", "pending", "none", "error"])
def test_github_not_green_starts_nothing(client, started, github, auto_project, ci):
    t, url = _pr_card(auto_project)
    github.ci[url] = ci
    assert t.id not in _sweep(client)
    assert url in github.asked
    assert _mine(started, t) == []
    assert main._store.rule_last_fired(AUTO_KEY, t.id, t.moved_at) is None


def test_github_turning_green_later_is_picked_up(client, started, github, auto_project):
    t, url = _pr_card(auto_project)
    github.ci[url] = "pending"
    _sweep(client)
    assert _mine(started, t) == []
    github.ci[url] = "success"
    _sweep(client)
    assert len(_mine(started, t)) == 1


def test_github_review_once_per_stay(client, started, github, auto_project):
    t, url = _pr_card(auto_project)
    github.ci[url] = "success"
    _sweep(client, t.id)
    assert len(_mine(started, t)) == 1
    _finish(started)
    github.asked.clear()
    _sweep(client)
    assert _mine(started, t) == []
    assert url not in github.asked  # already reviewed this stay: GitHub is not asked again
    time.sleep(1.1)  # moved_at has one-second resolution
    main._store.move_task(t.id, "in_progress", actor="test")
    main._store.move_task(t.id, "testing", actor="test")
    _sweep(client, t.id)
    assert len(_mine(started, t)) == 1


def test_github_sweep_skips_ineligible_cards(client, started, github, auto_project):
    manual = f"rvm{next(_pids)}"
    main._store.create_project(manual, manual.upper())  # auto_merge off
    off, off_url = _pr_card(manual)
    early, early_url = _pr_card(auto_project, status="in_progress")
    gone, gone_url = _pr_card(auto_project)
    main._store.archive_task(gone.id)
    for url in (off_url, early_url, gone_url):
        github.ci[url] = "success"
    _sweep(client)
    assert not {off_url, early_url, gone_url} & set(github.asked)
    assert not [j for j in started if j["task_id"] in {off.id, early.id, gone.id}]


def test_github_sweep_does_nothing_while_paused(client, started, github, auto_project):
    t, url = _pr_card(auto_project)
    github.ci[url] = "success"
    # Through rules.json: without that file, the engine's reload on the next event unpauses.
    client.post("/api/automation/pause", json={"paused": True})
    try:
        assert _sweep(client) == []
    finally:
        client.post("/api/automation/pause", json={"paused": False})
    assert url not in github.asked and _mine(started, t) == []


def test_worker_green_card_is_left_to_the_worker_trigger(client, started, github, auto_project):
    t = _auto_card(auto_project, status="in_progress")
    url = f"https://github.com/o/r/pull/{next(_prs)}"
    _put_status(client, t.id, pr=url)
    main._store.move_task(t.id, "testing", actor="test")
    assert wait_until(lambda: len(_mine(started, t)) == 1)
    _finish(started)
    _sweep(client)
    assert url not in github.asked and _mine(started, t) == []


def test_adding_pr_link_to_testing_card_checks_github(client, started, github, auto_project):
    t = _auto_card(auto_project)
    url = f"https://github.com/o/r/pull/{next(_prs)}"
    github.ci[url] = "success"
    r = client.post(f"/api/tasks/{t.id}/links", json={"type": "pr", "value": url})
    assert r.status_code == 201
    assert wait_until(lambda: len(_mine(started, t)) == 1)
    assert url in github.asked


def test_adding_pr_link_with_red_ci_starts_nothing(client, started, github, auto_project):
    t = _auto_card(auto_project)
    url = f"https://github.com/o/r/pull/{next(_prs)}"
    github.ci[url] = "failure"
    assert client.post(f"/api/tasks/{t.id}/links", json={"type": "pr", "value": url}).status_code == 201
    assert wait_until(lambda: url in github.asked)
    time.sleep(0.1)
    assert _mine(started, t) == []


def test_adding_pr_link_uses_a_green_worker_status_at_once(client, started, github, auto_project):
    t = _auto_card(auto_project)
    r = client.put(f"/api/tasks/{t.id}/agent-status", json={"state": "idle", "ci": "success"})
    assert r.status_code == 200 and _mine(started, t) == []  # no PR yet
    url = f"https://github.com/o/r/pull/{next(_prs)}"
    assert client.post(f"/api/tasks/{t.id}/links", json={"type": "pr", "value": url}).status_code == 201
    assert len(_mine(started, t)) == 1  # synchronous, like a move to Testing


def test_other_links_or_cards_outside_testing_ask_nothing(client, started, github, auto_project):
    early = _auto_card(auto_project, status="in_progress")
    url = f"https://github.com/o/r/pull/{next(_prs)}"
    github.ci[url] = "success"
    assert client.post(f"/api/tasks/{early.id}/links", json={"type": "pr", "value": url}).status_code == 201
    t = _auto_card(auto_project)
    assert client.post(f"/api/tasks/{t.id}/links",
                       json={"type": "url", "value": "https://example.com/x"}).status_code == 201
    time.sleep(0.2)
    assert url not in github.asked
    assert _mine(started, early) == [] and _mine(started, t) == []


def test_github_client_failure_is_fail_closed(client, started, auto_project):
    """The default test hook cannot make a gh client: nothing starts, nothing raises."""
    t, _ = _pr_card(auto_project)
    assert t.id not in _sweep(client)
    assert _mine(started, t) == []


# ---- retry of a review blocked by a transient failure ----------------------

TIMED_OUT = "review: claude timed out"


@pytest.fixture
def retry_now(monkeypatch):
    """No waiting period before a retry."""
    monkeypatch.setattr(review, "RETRY_AFTER_SEC", 0)


@pytest.fixture(autouse=True)
def _blocked_cards_do_not_leak(request):
    """A card a test leaves Blocked must not be retried by the next test's sweep."""
    yield
    if "client" not in request.fixturenames:
        return
    rules_mod._commands._queues.pop(REVIEW_KEY, None)
    for t in main._store.list_tasks(status="blocked"):
        main._store.archive_task(t.id)
    wait_until(lambda: main._feed.cursor == main._store.max_history_id())


def _blocked_by_review(pid, reason=TIMED_OUT, actor="agent:review"):
    t, url = _pr_card(pid)
    main._store.move_task(t.id, "blocked", actor=actor, comment=reason, expected_from="testing")
    return t, url


def _block_again(t, reason=TIMED_OUT):
    main._store.move_task(t.id, "blocked", actor="agent:review", comment=reason,
                          expected_from="testing")


def _sweep_blocked(client):
    return client.portal.call(lambda: review.sweep_blocked_reviews(main._store, force=True))


def _status(t):
    return main._store.get_task(t.id, history_limit=0).status


def _notes(t):
    return [h.comment or "" for h in main._store.get_task(t.id).history]


@pytest.fixture
def manual_project(client):
    pid = f"rvm{next(_pids)}"
    main._store.create_project(pid, pid.upper())
    return pid


def test_transient_block_is_retried(client, started, github, manual_project, retry_now):
    t, _ = _blocked_by_review(manual_project)
    assert t.id in _sweep_blocked(client)
    assert _status(t) == "testing"
    assert [j["args"][-2:] for j in _mine(started, t)] == [[t.id, "button"]]
    last = main._store.get_task(t.id).history[-1]
    assert last.actor == "agent:review" and last.from_status == "blocked"
    assert "claude timed out" in last.comment and "attempt 1 of 2" in last.comment


def test_unavailable_claude_is_transient_too(client, started, github, manual_project, retry_now):
    t, _ = _blocked_by_review(manual_project, "review: claude CLI not found")
    _sweep_blocked(client)
    assert _status(t) == "testing" and len(_mine(started, t)) == 1


def _auto_blocked(pid, reason=TIMED_OUT):
    """A card whose ``auto`` review (an AUTO_KEY firing on its stay in Testing) was blocked."""
    t, url = _pr_card(pid)
    main._store.record_rule_firing(AUTO_KEY, t.id, t.moved_at)
    main._store.move_task(t.id, "blocked", actor="agent:review", comment=reason,
                          expected_from="testing")
    return t, url


def test_retry_in_auto_project_is_an_auto_review(client, started, github, auto_project, retry_now):
    t, _ = _auto_blocked(auto_project)
    _sweep_blocked(client)
    assert [j["args"][-2:] for j in _mine(started, t)] == [[t.id, "auto"]]
    moved_at = main._store.get_task(t.id, history_limit=0).moved_at
    # The GitHub CI sweep must not start a second auto review for this stay.
    assert main._store.rule_last_fired(AUTO_KEY, t.id, moved_at) is not None


def test_auto_retry_chain_stays_auto(client, started, github, auto_project, retry_now):
    t, _ = _auto_blocked(auto_project)
    _sweep_blocked(client)
    _finish(started)
    _block_again(t)
    _sweep_blocked(client)
    assert [j["args"][-1] for j in _mine(started, t)] == ["auto"]


def test_button_review_in_auto_project_is_retried_as_button(
        client, started, github, auto_project, retry_now):
    """The mode comes from the blocked run, not from the project's toggle."""
    t, _ = _blocked_by_review(auto_project)  # no AUTO_KEY firing: a Review & merge click
    _sweep_blocked(client)
    assert [j["args"][-2:] for j in _mine(started, t)] == [[t.id, "button"]]


def test_auto_review_is_not_retried_once_auto_merge_is_off(
        client, started, github, auto_project, retry_now):
    """Turning Auto-merge off stops unattended merges: a timed-out auto review is never
    retried as a button review, which has no sensitive-files gate (review round 1)."""
    t, _ = _auto_blocked(auto_project)
    main._store.update_project(auto_project, auto_merge=False)
    assert t.id not in _sweep_blocked(client)
    assert _status(t) == "blocked" and _mine(started, t) == []
    notes = [n for n in _notes(t) if "Auto-merge is off" in n]
    assert len(notes) == 1 and "Review & merge" in notes[0]
    _sweep_blocked(client)
    assert len([n for n in _notes(t) if "Auto-merge is off" in n]) == 1  # said once


def test_fresh_transient_block_waits(client, started, github, manual_project):
    t, _ = _blocked_by_review(manual_project)
    _sweep_blocked(client)
    assert _status(t) == "blocked" and _mine(started, t) == []


def test_retries_are_capped_then_left_blocked_with_a_comment(
        client, started, github, manual_project, retry_now):
    t, _ = _blocked_by_review(manual_project)
    for attempt in (1, 2):
        _sweep_blocked(client)
        assert _status(t) == "testing", attempt
        _finish(started)
        _block_again(t)
    _sweep_blocked(client)
    assert _status(t) == "blocked" and _mine(started, t) == []
    gave_up = [n for n in _notes(t) if "automatic retries" in n]
    assert len(gave_up) == 1 and "Review & merge" in gave_up[0]
    _sweep_blocked(client)
    assert len([n for n in _notes(t) if "automatic retries" in n]) == 1  # said once


def test_a_person_unblocking_starts_a_fresh_retry_budget(
        client, started, github, manual_project, retry_now):
    t, _ = _blocked_by_review(manual_project)
    for _ in (1, 2):
        _sweep_blocked(client)
        _finish(started)
        _block_again(t)
    main._store.move_task(t.id, "testing", actor="user", expected_from="blocked")
    _block_again(t)
    _sweep_blocked(client)
    assert _status(t) == "testing" and len(_mine(started, t)) == 1


def test_no_retry_without_review_runs_left(client, started, github, manual_project, retry_now):
    t, _ = _blocked_by_review(manual_project)
    main._store.bump_command_runs(REVIEW_KEY, t.id, review.REVIEW_MAX_RUNS)
    _sweep_blocked(client)
    assert _status(t) == "blocked" and _mine(started, t) == []
    assert any("automatic retries" in n or "runs" in n for n in _notes(t)[-1:])


@pytest.mark.parametrize("reason", [
    "review: still not clean after 2 fix rounds:\nmerge conflicts with main",
    "review: merge refused: not mergeable",
    "review: could not read the review verdict: no structured_output",
    "review: PR #3 was closed without merging",
])
def test_real_blocks_are_never_retried(client, started, github, manual_project, retry_now, reason):
    t, _ = _blocked_by_review(manual_project, reason)
    _sweep_blocked(client)
    assert _status(t) == "blocked" and _mine(started, t) == []
    assert _notes(t)[-1] == reason


def test_blocks_by_someone_else_are_left_alone(client, started, github, manual_project, retry_now):
    t, url = _blocked_by_review(manual_project, actor="claude:T-1")
    github.state[url] = "MERGED"
    _sweep_blocked(client)
    assert _status(t) == "blocked" and _mine(started, t) == []
    assert url not in github.viewed


@pytest.mark.parametrize("reason", [TIMED_OUT, "review: merge refused: not mergeable"])
def test_blocked_card_with_merged_pr_moves_to_done(client, started, github, manual_project, reason):
    t, url = _blocked_by_review(manual_project, reason)
    github.state[url] = "MERGED"
    assert t.id in _sweep_blocked(client)
    assert _status(t) == "done" and _mine(started, t) == []
    last = main._store.get_task(t.id).history[-1]
    assert last.actor == "agent:review" and last.comment == f"✅ PR #{url.rsplit('/', 1)[1]} was already merged"


@pytest.mark.parametrize("state", ["CLOSED", "error"])
def test_closed_pr_or_github_error_moves_nothing(client, started, github, manual_project, retry_now, state):
    t, url = _blocked_by_review(manual_project)
    github.state[url] = state
    assert t.id not in _sweep_blocked(client)
    assert _status(t) == "blocked" and _mine(started, t) == []


def test_blocked_sweep_does_nothing_while_paused(client, started, github, manual_project, retry_now):
    t, url = _blocked_by_review(manual_project)
    # Through rules.json: without that file, the engine's reload on the next event unpauses.
    client.post("/api/automation/pause", json={"paused": True})
    try:
        assert _sweep_blocked(client) == []
    finally:
        client.post("/api/automation/pause", json={"paused": False})
    assert _status(t) == "blocked" and url not in github.viewed


def test_blocked_sweep_is_throttled(client, started, github, manual_project, retry_now, monkeypatch):
    monkeypatch.setattr(review, "_blocked_swept_at", None)
    t, _ = _blocked_by_review(manual_project)
    t2, _ = _blocked_by_review(manual_project)
    client.portal.call(review.sweep_blocked_reviews, main._store)
    assert _status(t) == "testing"
    client.portal.call(review.sweep_blocked_reviews, main._store)
    assert _status(t2) == "testing"  # both handled by the first pass
    github.viewed.clear()
    _block_again(t)
    client.portal.call(review.sweep_blocked_reviews, main._store)
    assert github.viewed == [] and _status(t) == "blocked"


def test_paused_sweep_does_not_use_up_the_throttle(
        client, started, github, manual_project, retry_now, monkeypatch):
    """Review round 1 nit: after Unpause, blocked reviews must not wait another 10 minutes."""
    monkeypatch.setattr(review, "_blocked_swept_at", None)
    t, _ = _blocked_by_review(manual_project)
    client.post("/api/automation/pause", json={"paused": True})
    try:
        assert client.portal.call(review.sweep_blocked_reviews, main._store) == []
    finally:
        client.post("/api/automation/pause", json={"paused": False})
    assert t.id in client.portal.call(review.sweep_blocked_reviews, main._store)
    assert _status(t) == "testing"


def test_review_sweep_runs_both_sweeps(client, started, github, auto_project, manual_project,
                                       retry_now, monkeypatch):
    monkeypatch.setattr(review, "_blocked_swept_at", None)
    green, green_url = _pr_card(auto_project)
    github.ci[green_url] = "success"
    blocked, _ = _blocked_by_review(manual_project)
    client.portal.call(review.review_sweep, main._store)
    assert len(_mine(started, green)) == 1
    assert _status(blocked) == "testing"
