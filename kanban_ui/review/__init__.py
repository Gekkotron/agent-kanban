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
import time
from datetime import UTC, datetime
from typing import Any, Literal

from kanban_store import Store
from kanban_store.store import env_review_max_concurrent
from kanban_ui.automation import rules as rules_mod

log = logging.getLogger("kanban.review")

REVIEW_KEY = "builtin:review"
AUTO_KEY = "builtin:review-auto"
REVIEW_MAX_RUNS = 3
REVIEW_ACTOR = "agent:review"  # the runner's X-Kanban-Actor (adapters.Board)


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


# ---- retry of a review blocked by a transient failure ----------------------
#
# The runner blocks a card when Claude itself failed (timed out, CLI missing),
# and nothing else would ever try again. Every BLOCKED_SWEEP_EVERY, the board
# looks at the Blocked cards the review blocked: a PR merged meanwhile moves
# the card to Done; a transient block at least RETRY_AFTER_SEC old is retried,
# MAX_AUTO_RETRIES times in a row at most. Real blocks (conflicts, findings,
# a refused merge) are never retried.

MAX_AUTO_RETRIES = 2
RETRY_AFTER_SEC = 15 * 60
BLOCKED_SWEEP_EVERY = 10 * 60
BLOCKED_HISTORY = 60  # newest history rows read per card
RETRY_NOTE = "review: retrying after a transient failure"
GAVE_UP_NOTE = "review: still failing after automatic retries"
AUTO_OFF_NOTE = "review: not retried, Auto-merge is off"

_blocked_swept_at: float | None = None


def _review_block(task: Any) -> tuple[str, int, bool, str | None] | None:
    """``(reason, retries, gave_up, stay)`` when the review moved ``task`` into Blocked last.

    ``retries`` counts the automatic retries in a row that led here: each one a
    move back to Testing by the review, after a transient block by the review.
    A move by anyone else ends the streak. ``gave_up`` says the give-up comment
    (or the Auto-merge-off one) was already written for this block. ``stay`` is the
    ``moved_at`` of the stay in Testing that ended in this block (the anchor an
    ``auto`` review records under AUTO_KEY), None when it is not in the history read.
    """
    from kanban_ui.review import core

    moves = [h for h in reversed(task.history) if h.action == "move"]
    if not moves:
        return None
    last = moves[0]
    if last.to_status != "blocked" or last.actor != REVIEW_ACTOR:
        return None
    gave_up = any(
        h.action == "comment" and h.actor == REVIEW_ACTOR and h.id > last.id
        and (h.comment or "").startswith((GAVE_UP_NOTE, AUTO_OFF_NOTE))
        for h in task.history)
    entries = [h for h in reversed(task.history)
               if h.action in ("move", "create") and h.to_status and h.id < last.id]
    stay = entries[0].ts if entries and entries[0].to_status == "testing" else None
    retries, i = 0, 1
    while i < len(moves):
        m = moves[i]
        if not (m.actor == REVIEW_ACTOR and m.from_status == "blocked"
                and m.to_status == "testing" and (m.comment or "").startswith(RETRY_NOTE)):
            break
        retries += 1
        before = moves[i + 1] if i + 1 < len(moves) else None
        if not (before is not None and before.actor == REVIEW_ACTOR
                and before.to_status == "blocked" and core.is_transient_block(before.comment)):
            break
        i += 2
    return (last.comment or "").strip(), retries, gave_up, stay


def _age_sec(ts: str) -> float:
    try:
        moved = datetime.fromisoformat(ts)
    except (TypeError, ValueError):
        return 0.0
    if moved.tzinfo is None:
        moved = moved.replace(tzinfo=UTC)
    return (datetime.now(UTC) - moved).total_seconds()


def github_pr_states(urls: list[str]) -> dict[str, tuple[str, int | None]]:
    """``url -> (state, number)`` read from GitHub; a URL that failed is left out.

    Blocking (runs ``gh``): call it from a worker thread.
    """
    out: dict[str, tuple[str, int | None]] = {}
    if not urls:
        return out
    try:
        gh = _github_client()
    except Exception as e:  # noqa: BLE001 — no gh, no token: nothing moves
        log.warning("blocked reviews: no gh client: %s", e)
        return out
    for url in urls:
        try:
            pr = gh.pr(url)
            out[url] = (str(pr.get("state") or ""), pr.get("number"))
        except Exception as e:  # noqa: BLE001
            log.warning("blocked reviews: gh pr view %s failed: %s", url, e)
    return out


def _blocked_mode(store: Store, task: Any, stay: str | None) -> Literal["button", "auto"]:
    """The mode of the review that was blocked: ``auto`` when an auto review fired on its stay
    in Testing (or that stay is unknown: the stricter mode), else ``button``. Read from the
    run, never from the project's toggle, so a retry cannot turn an auto review into a
    button one, which has no sensitive-files gate."""
    if stay is None or store.rule_last_fired(AUTO_KEY, task.id, stay):
        return "auto"
    return "button"


def _retry_review(store: Store, task: Any, reason: str, retries: int,
                  stay: str | None = None) -> str | None:
    """Move a transiently blocked card back to Testing and start its review again, in the
    blocked run's own mode."""
    from kanban_store import StatusConflict

    cmds = rules_mod._commands
    if (REVIEW_KEY, task.id) in cmds._running or cmds._is_queued(REVIEW_KEY, task.id):
        return None
    mode = _blocked_mode(store, task, stay)
    project = store.get_project(task.project_id)
    if mode == "auto" and not (project is not None and project.auto_merge):
        # Auto-merge was turned off after the run started: no unattended merge any more.
        store.add_comment(
            task.id,
            f"{AUTO_OFF_NOTE} ({reason.removeprefix('review: ')}): "
            "move the card to Testing and click Review & merge to try again",
            actor=REVIEW_ACTOR)
        return None
    runs = store.command_runs(REVIEW_KEY, task.id)
    if retries >= MAX_AUTO_RETRIES or runs >= REVIEW_MAX_RUNS:
        why = (f"{retries} retries" if retries >= MAX_AUTO_RETRIES
               else f"{runs} review runs used")
        store.add_comment(
            task.id,
            f"{GAVE_UP_NOTE} ({reason.removeprefix('review: ')}, {why}): "
            "move the card to Testing and click Review & merge to try again",
            actor=REVIEW_ACTOR)
        return None
    try:
        moved = store.move_task(
            task.id, "testing", actor=REVIEW_ACTOR, expected_from="blocked",
            comment=f"{RETRY_NOTE} ({reason.removeprefix('review: ')}), "
                    f"attempt {retries + 1} of {MAX_AUTO_RETRIES}")
    except StatusConflict:
        return None  # someone moved it meanwhile
    result = submit_review(store, moved, mode)
    if mode == "auto":
        # This stay in Testing is reviewed: the GitHub CI sweep must not start another.
        store.record_rule_firing(AUTO_KEY, moved.id, moved.moved_at)
    return result


def _merged_to_done(store: Store, task: Any, number: int | None) -> bool:
    from kanban_store import StatusConflict

    try:
        store.move_task(task.id, "done", actor=REVIEW_ACTOR, expected_from="blocked",
                        comment=f"✅ PR #{number} was already merged")
        return True
    except StatusConflict:
        return False


async def sweep_blocked_reviews(store: Store, *, force: bool = False) -> list[str]:
    """Settle the Blocked cards the review blocked; returns the ids of the cards it moved.

    A card whose PR is merged moves to Done. A transient block (``core.TRANSIENT_BLOCKS``)
    at least ``RETRY_AFTER_SEC`` old, on an open PR, goes back to Testing with its review
    started again, at most ``MAX_AUTO_RETRIES`` times in a row; then one comment says so
    and the card stays Blocked. Runs at most every ``BLOCKED_SWEEP_EVERY`` unless
    ``force``. Honours Pause. Must run on the event loop; ``gh`` runs in a worker thread.
    Never raises.
    """
    global _blocked_swept_at
    try:
        from kanban_ui.review import core

        now = time.monotonic()
        if (not force and _blocked_swept_at is not None
                and now - _blocked_swept_at < BLOCKED_SWEEP_EVERY):
            return []
        if rules_mod._status.get("paused"):
            return []  # before the stamp: after Unpause, the next pass runs at once
        _blocked_swept_at = now
        cands = []
        for task in store.list_tasks(status="blocked"):
            url = pr_url_for(store, task)
            if not url:
                continue
            full = store.get_task(task.id, history_limit=BLOCKED_HISTORY)
            block = _review_block(full) if full is not None else None
            if block is not None:
                cands.append((full, url, block))
        if not cands:
            return []
        states = await asyncio.to_thread(github_pr_states, sorted({u for _, u, _ in cands}))
        moved = []
        for task, url, (reason, retries, gave_up, stay) in cands:
            if url not in states:
                continue  # GitHub did not answer: fail closed
            state, number = states[url]
            if state == "MERGED":
                if _merged_to_done(store, task, number):
                    moved.append(task.id)
                continue
            if (state != "OPEN" or gave_up or not core.is_transient_block(reason)
                    or _age_sec(task.moved_at) < RETRY_AFTER_SEC):
                continue
            if _retry_review(store, task, reason, retries, stay) is not None:
                moved.append(task.id)
        return moved
    except Exception:  # noqa: BLE001 — a trigger must never break its caller
        log.exception("blocked review sweep failed")
        return []


async def review_sweep(store: Store) -> list[str]:
    """The autopilot's review loop: GitHub CI of Testing cards, then the blocked reviews."""
    started = await sweep_github_ci(store)
    return started + await sweep_blocked_reviews(store)
