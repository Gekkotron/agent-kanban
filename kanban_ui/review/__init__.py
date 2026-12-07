"""Built-in review job: ``python -m kanban_ui.review <task_id> <mode>``.

The job is submitted through the same CommandRunner as rules.json commands
(one per card, concurrency cap, persisted queue), under a built-in rule that
``CommandRunner.restore`` always knows about.
"""
from __future__ import annotations

import asyncio
import logging
import os
import sys
from typing import Any, Literal

from kanban_store import Store
from kanban_store.store import env_review_max_concurrent
from kanban_ui.automation import rules as rules_mod

log = logging.getLogger("kanban.review")

REVIEW_KEY = "builtin:review"
AUTO_KEY = "builtin:review-auto"
REVIEW_MAX_RUNS = 3


def _board_url() -> str:
    host = os.environ.get("KANBAN_HOST") or "127.0.0.1"
    port = os.environ.get("KANBAN_PORT") or "7777"
    return f"http://{host}:{port}"


def review_rule(store: Store | None = None) -> dict[str, Any]:
    if store is not None:
        max_concurrent = store.get_settings()["max_reviewers"]
    else:
        max_concurrent = env_review_max_concurrent()
    return {
        "id": REVIEW_KEY,
        "name": "review",
        "trigger": {"type": "manual"},
        "action": {
            "type": "run_command",
            "cmd": sys.executable,
            "args": ["-m", "kanban_ui.review", "{task_id}", "{mode}"],
            "env": {"KANBAN_URL": _board_url()},
            "log_file": rules_mod._default_log_file("review"),
            "max_concurrent": max_concurrent,
            "max_runs": REVIEW_MAX_RUNS,
        },
    }


def apply_review_limit(store: Store) -> None:
    """Apply the stored reviewer limit now. Must run on the event loop."""
    cmds = rules_mod._commands
    cmds._limits[REVIEW_KEY] = store.get_settings()["max_reviewers"]
    cmds.drain(REVIEW_KEY)


def pr_url_for(store: Store, task: Any) -> str | None:
    status = store.get_agent_status(task.id)
    if status is not None and status.pr_url:
        return status.pr_url
    for link in task.links:
        if link.get("type") == "pr":
            return link["value"]
    return None


def review_refusal(store: Store, task: Any) -> str | None:
    if task.archived_at:
        return "card is archived"
    if task.status != "testing":
        return f"card must be in testing (is {task.status})"
    if not pr_url_for(store, task):
        return "card has no PR (agent status or pr link)"
    cmds = rules_mod._commands
    if (REVIEW_KEY, task.id) in cmds._running or cmds._is_queued(REVIEW_KEY, task.id):
        return "a review is already queued or running for this card"
    return None


def submit_review(store: Store, task: Any, mode: Literal["button", "auto"]) -> str:
    rule = review_rule(store)
    ctx = {"task_id": task.id, "mode": mode,
           "project_id": task.project_id, "title": task.title}
    return rules_mod._submit_command(store, task.id, rule["action"], ctx, rule)


def maybe_auto_review(
    store: Store, task_id: str, *, github_ci: tuple[str, str] | None = None,
) -> str | None:
    """Submit an ``auto`` review when the project opted in and CI is green.

    CI is green when the worker's reported status says so, or when
    ``github_ci`` (``(pr_url, state)`` read from GitHub by
    :func:`sweep_github_ci`) says ``success`` for the card's current PR.

    Fires at most once per stay in Testing (anchored on ``moved_at``). Must run
    on the event loop (it starts the job). Never raises. ``moved_at`` has
    1-second resolution, so leaving and re-entering Testing within the same
    second counts as the same stay.
    """
    try:
        task = store.get_task(task_id, history_limit=0)
        if task is None or task.status != "testing" or task.archived_at:
            return None
        project = store.get_project(task.project_id)
        if project is None or not project.auto_merge:
            return None
        if rules_mod._status.get("paused"):
            return None
        url = pr_url_for(store, task)
        if not url:
            return None
        status = store.get_agent_status(task.id)
        worker_green = status is not None and status.ci == "success"
        github_green = github_ci == (url, "success")
        if not (worker_green or github_green):
            return None
        if review_refusal(store, task) is not None:
            return None
        if store.rule_last_fired(AUTO_KEY, task.id, task.moved_at):
            return None
        result = submit_review(store, task, "auto")
        store.record_rule_firing(AUTO_KEY, task.id, task.moved_at)
        return result
    except Exception:  # noqa: BLE001 — a trigger must never break its caller
        log.exception("auto review failed for %s", task_id)
        return None


# ---- auto review from GitHub's CI ------------------------------------------
#
# Cards finished by an interactive session never report a worker status, so
# the board reads their PR's CI from GitHub itself: every minute (the
# autopilot runner's sync cadence) and when a ``pr`` link is added.


def _github_client() -> Any:
    """A gh client for the review user. Tests replace this hook."""
    from kanban_ui.review.adapters import Gh

    return Gh()


def github_ci_states(urls: list[str]) -> dict[str, str]:
    """GitHub's CI state of each PR, fail closed: an error reads as ``none``.

    Blocking (runs ``gh``): call it from a worker thread.
    """
    from kanban_ui.review import core

    states = {u: "none" for u in urls}
    if not urls:
        return states
    try:
        gh = _github_client()
    except Exception as e:  # noqa: BLE001 — no gh, no token: nothing is green
        log.warning("auto review: no gh client: %s", e)
        return states
    for url in urls:
        try:
            states[url] = core.ci_state(gh.checks(url))
        except Exception as e:  # noqa: BLE001
            log.warning("auto review: gh pr checks %s failed: %s", url, e)
    return states


def github_candidates(store: Store, only: str | None = None) -> list[tuple[str, str]]:
    """``(task_id, pr_url)`` of the cards whose CI must be read from GitHub.

    Testing cards in Auto-merge projects with a PR, whose worker status does
    not already say CI is green (that path triggers on its own), that were not
    auto-reviewed during this stay in Testing and have no review queued or
    running. Must run on the event loop.
    """
    if rules_mod._status.get("paused"):
        return []
    out = []
    for project in store.list_projects():
        if not project.auto_merge:
            continue
        for task in store.list_tasks(status="testing", project_id=project.id):
            if only is not None and task.id != only:
                continue
            status = store.get_agent_status(task.id)
            if status is not None and status.ci == "success":
                continue
            if review_refusal(store, task) is not None:
                continue
            if store.rule_last_fired(AUTO_KEY, task.id, task.moved_at):
                continue
            out.append((task.id, pr_url_for(store, task)))
    return out


async def sweep_github_ci(store: Store, only: str | None = None) -> list[str]:
    """Start an auto review for each candidate card whose PR is green on GitHub.

    ``only`` limits the sweep to one card. Returns the ids of the cards a
    review was started (or queued) for. Must run on the event loop; ``gh``
    runs in a worker thread. Never raises.
    """
    try:
        cands = github_candidates(store, only)
        if not cands:
            return []
        states = await asyncio.to_thread(github_ci_states, sorted({u for _, u in cands}))
        started = []
        for task_id, url in cands:
            if maybe_auto_review(store, task_id, github_ci=(url, states.get(url, "none"))):
                started.append(task_id)
        return started
    except Exception:  # noqa: BLE001 — a trigger must never break its caller
        log.exception("auto review sweep failed")
        return []


_checks: set[asyncio.Task] = set()


def check_github_soon(store: Store, task_id: str) -> None:
    """Read one card's PR CI from GitHub in the background. Must run on the event loop."""
    t = asyncio.get_running_loop().create_task(
        sweep_github_ci(store, task_id), name=f"auto-review-ci-{task_id}")
    _checks.add(t)
    t.add_done_callback(_checks.discard)
