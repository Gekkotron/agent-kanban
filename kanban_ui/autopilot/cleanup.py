"""Clean up a finished card's app-managed worktree once its slot is released.

The kanban-sync runs this every minute, right after slots.release_finished. A released slot entry
(state != running) with a `worktree` and no `worktree_cleanup` yet is handled once its card is final:
  - Done, PR merged, checkout clean (se reports no uncommitted and no unpushed work):
    `se worktree delete ITEM_ID` (never --force);
  - otherwise (Blocked, Cancelled, unmerged PR, local work, or a refused delete):
    `se worktree close ITEM_ID`, which ends the session and keeps the checkout.
A card released at testing or uat waits for its final status, so a later merge still gets a delete.
The result is written once to the entry as `worktree_cleanup`: deleted | closed | failed | gone
(gone: neither se nor the disk has it any more, e.g. removed by hand; no card comment then).
A primary worktree, or one outside the card's project, is never touched.
"""
from __future__ import annotations

import glob
import json
import logging
import os
import subprocess
import urllib.error

from kanban_ui.autopilot import config, slots, sync

log = logging.getLogger("kanban.autopilot")

FINAL = ("done", "blocked", "cancelled")
TIMEOUT = 60  # seconds: a delete removes a whole checkout


class SeError(RuntimeError):
    pass


def _se(*args):
    """Run `se ARGS --json`; return its JSON, raise SeError on any failure (se missing included)."""
    try:
        p = subprocess.run([config.se_bin(), *args, "--json"], capture_output=True, text=True,
                           timeout=TIMEOUT, env=config.subprocess_env(), check=False)
    except (OSError, subprocess.SubprocessError) as e:
        raise SeError(f"se not runnable ({type(e).__name__}: {e})") from e
    try:
        data = json.loads(p.stdout)
    except ValueError:
        data = None
    if p.returncode != 0 or not isinstance(data, dict):
        err = (data or {}).get("error") if isinstance(data, dict) else None
        detail = (err or {}).get("message") or (err or {}).get("code") or (p.stderr or p.stdout)
        raise SeError(f"se {' '.join(args[:2])} failed ({p.returncode}): {str(detail).strip()[:200]}")
    return data


def _items(data):
    """Every worktree item (a dict with id, project_id and path) in `se workspace list --json`."""
    out = []

    def walk(o):
        if isinstance(o, dict):
            if o.get("id") and o.get("project_id") and o.get("path"):
                out.append(o)
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    walk(data)
    return out


def _real(path):
    return os.path.realpath(path) if path else ""


def find_item(items, repo, worktree):
    """The se item for `worktree` (a path or a bare name) inside the project whose primary checkout
    is `repo`, or None."""
    if not repo:
        return None
    projects = {i["project_id"] for i in items if i.get("is_primary") and _real(i["path"]) == _real(repo)}
    name = os.path.basename(worktree.rstrip("/"))
    real = _real(worktree) if os.sep in worktree else None
    for i in items:
        if i["project_id"] in projects and (_real(i["path"]) == real or i.get("worktree") == name):
            return i
    return None


def _pr_url(entry, card):
    if sync._is_pr_url(entry.get("pr")):
        return entry["pr"]
    for link in card.get("links") or []:
        if link.get("type") == "pr" and sync._is_pr_url(link.get("value")):
            return link["value"]
    return None


def _merged(item, entry, card, gh):
    if str((item.get("pr") or {}).get("state") or "").lower() == "merged":
        return True
    url = _pr_url(entry, card)
    if not url or gh is None:
        return False
    try:
        return str(gh.pr_state(url) or "").upper() == "MERGED"
    except Exception as e:  # noqa: BLE001  unknown merge state: close, never delete
        log.warning(f"kanban-sync: PR state of {url} unavailable: {type(e).__name__}: {e}")
        return False


def _clean(item):
    local = item.get("local") or {}
    return local.get("uncommitted") == 0 and local.get("unpushed") == 0


def decide(card, item, entry, gh):
    """(action, reason): ("delete", "") or ("close", why the checkout is kept)."""
    status = card.get("status")
    if status != "done":
        return "close", f"card {status}"
    if not _merged(item, entry, card, gh):
        return "close", "PR not merged"
    if not _clean(item):
        return "close", "uncommitted or unpushed work"
    return "delete", ""


def _act(item, action, reason):
    """Run the se action; returns (result, reason). Never raises."""
    if action == "delete":
        try:
            _se("worktree", "delete", item["id"])
            return "deleted", ""
        except SeError as e:
            reason = f"delete refused ({e})"
    try:
        _se("worktree", "close", item["id"])
        return "closed", reason
    except SeError as e:
        return "failed", f"{reason + '; ' if reason else ''}close failed ({e})"


def _pending(state_dir):
    """[(state file, card id, entry)] for released entries not cleaned up yet."""
    out = []
    for p in sorted(glob.glob(os.path.join(state_dir, "*" + slots.SUFFIX))):
        for cid, e in slots.load(p).items():
            if (isinstance(e, dict) and e.get("worktree") and e.get("state") != "running"
                    and "worktree_cleanup" not in e):
                out.append((p, cid, e))
    return out


def _still_pending(state_dir, p, cid, wt):
    with slots.locked(state_dir):
        e = slots.load(p).get(cid)
        return isinstance(e, dict) and e.get("worktree") == wt and e.get("state") != "running" \
            and "worktree_cleanup" not in e


def _record(state_dir, p, cid, wt, result):
    """Write the result unless the entry changed meanwhile (kanban-main reclaimed or dropped it)."""
    with slots.locked(state_dir):
        data = slots.load(p)
        e = data.get(cid)
        if isinstance(e, dict) and e.get("worktree") == wt and "worktree_cleanup" not in e:
            e["worktree_cleanup"] = result
            slots.save(p, data)


def _comment(board, cid, text):
    try:
        board.comment(cid, text)
    except Exception as e:  # noqa: BLE001  the result is recorded already; never repeat the cleanup
        log.warning(f"kanban-sync: {cid}: cleanup comment not posted: {type(e).__name__}: {e}")


def cleanup_released(board, state_dir, gh):
    """Clean up the worktree of each released, final card once. Returns [(card, worktree name, result)].

    board needs task(cid), projects() and comment(cid, text); gh needs pr_state(url).
    """
    todo = _pending(state_dir)
    if not todo:
        return []
    done = []
    repos = items = se_error = None
    for p, cid, entry in todo:
        wt = entry["worktree"]
        name = os.path.basename(wt.rstrip("/"))
        try:
            card = board.task(cid) or {}
        except urllib.error.HTTPError as e:
            if e.code != 404:
                log.warning(f"kanban-sync: {cid}: cannot read the card, cleanup later: {e}")
                continue
            card = None  # deleted from the board: nothing to comment on, leave the worktree alone
        except Exception as e:  # noqa: BLE001
            log.warning(f"kanban-sync: {cid}: cannot read the card, cleanup later: {type(e).__name__}: {e}")
            continue
        if card is not None and card.get("status") not in FINAL:
            continue
        if not _still_pending(state_dir, p, cid, wt):
            continue
        result, reason = "failed", "card no longer on the board"
        if card is not None:
            if repos is None:
                try:
                    repos = {pr["id"]: pr.get("path") or "" for pr in board.projects()}
                except Exception as e:  # noqa: BLE001
                    log.warning(f"kanban-sync: board projects unavailable, cleanup later: {e}")
                    return done
            if items is None and se_error is None:
                try:
                    items = _items(_se("workspace", "list"))
                except SeError as e:
                    se_error = str(e)
            repo = repos.get(card.get("project_id"), "")
            if se_error:
                reason = se_error
            elif _real(wt) == _real(repo):
                reason = "primary worktree, left alone"
            else:
                item = find_item(items, repo, wt)
                if item is None:
                    if os.sep in wt and not os.path.exists(wt):
                        result, reason = "gone", ""
                    else:
                        reason = "worktree not found in super.engineering for this project"
                elif item.get("is_primary"):
                    reason = "primary worktree, left alone"
                else:
                    result, reason = _act(item, *decide(card, item, entry, gh))
        _record(state_dir, p, cid, wt, result)
        log.info(f"kanban-sync: {cid}: worktree {name} {result}" + (f": {reason}" if reason else ""))
        done.append((cid, name, result))
        if card is None or result == "gone":
            continue
        if result == "deleted":
            _comment(board, cid, f"worktree {name} deleted")
        elif result == "closed":
            _comment(board, cid, f"worktree {name} closed, files kept on disk: {reason}")
        else:
            _comment(board, cid, f"worktree {name} cleanup failed: {reason}. Clean it up by hand.")
    return done
