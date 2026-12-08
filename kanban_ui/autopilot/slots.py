"""Board discovery and worker-slot bookkeeping for the kanban main agent.

  kanban projects [--json]                every active board project: board id, slug, repo, super.engineering
                                          project id, target branch, Approved count, running workers
  kanban queue [--json]                   every Approved card in pick order: project priority
                                          (high > normal > low), then card priority, then oldest
  kanban status                           running workers per project and in total
  kanban claim   <slug> <card>            take a worker slot: exit 0 ok, exit 3 no slot (cap reached)
  kanban set     <slug> <card> k=v ...    update a claimed card (worktree, label, pr, ...)
  kanban release <slug> <card> <state>    end a card: done | blocked | cancelled
  kanban drop    <slug> <card>            forget a claim whose worker never started

Caps come from the board (Settings, per-project overrides), falling back to built-in defaults
(4 total, 2 per project) when the board is down. A high-priority project with Approved cards and no
worker running holds one slot of the total: `claim` refuses that slot to every other project, except
another high-priority project with no worker running; normal and low projects only change the order.
State: <state_dir>/<slug>-main-agent-state.json,
  {"T-012": {"label", "worktree", "started", "state": "running|done|blocked|cancelled", ...}}
(a release adds `ended`, UTC; the kanban-sync adds `released_by` and, once it cleaned up the worktree, `worktree_cleanup` and `cleanup_checked`).
Every write holds one file lock, so the caps hold across projects and agents.
"""
import contextlib
import datetime
import fcntl
import glob
import json
import logging
import os
import re
import subprocess
import sys
import urllib.request

from kanban_ui.autopilot import config, sync

log = logging.getLogger("kanban.autopilot")

SUFFIX = "-main-agent-state.json"
# MAIN_AGENT.md step 2 for finished cards (testing needs a PR link too). "back in approved or
# backlog -> cancelled" stays with kanban-main: it claims a slot before it moves the card out of
# approved, so a sync reading the card in that gap would release a fresh claim.
FINISHED = {"blocked": "blocked", "uat": "done", "done": "done", "cancelled": "done"}
RANK = {"critical": 0, "high": 1, "normal": 2, "low": 3}
PROJECT_RANK = {"high": 0, "normal": 1, "low": 2}


def slugify(name):
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def state_path(slug):
    return os.path.join(str(config.state_dir()), slug + SUFFIX)


def load(p):
    try:
        with open(p) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save(p, d):
    tmp = p + ".tmp"
    with open(tmp, "w") as f:
        json.dump(d, f, indent=2)
        f.write("\n")
    os.replace(tmp, p)


def utc_now():
    return datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def running(d):
    return [k for k, v in d.items() if isinstance(v, dict) and v.get("state") == "running"]


@contextlib.contextmanager
def locked(state_dir=None):
    """The one lock every slot-file write holds."""
    d = str(state_dir or config.state_dir())
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, ".kanban-slot.lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def finished_state(card):
    """The release state for a finished card (done | blocked), None while its worker may still be on it."""
    status = card.get("status")
    if status == "testing":
        has_pr = any(link.get("type") == "pr" and link.get("value") for link in card.get("links") or [])
        return "done" if has_pr else None
    return FINISHED.get(status)


def release_finished(task, state_dir=None):
    """Release every running slot whose card is finished; task(card_id) returns the board card.

    The kanban-sync runs this every minute, so a slot is freed even when kanban-main never hears
    that its worker finished. A card the board cannot return keeps its slot.
    Returns [(slug, card, state)] for the slots it released.
    """
    d = str(state_dir or config.state_dir())
    todo = {}
    for p in sorted(glob.glob(os.path.join(d, "*" + SUFFIX))):
        for cid in running(load(p)):
            try:
                state = finished_state(task(cid) or {})
            except Exception as e:  # noqa: BLE001
                log.warning(f"kanban-sync: {cid}: cannot read the card, slot kept: {type(e).__name__}: {e}")
                continue
            if state:
                todo.setdefault(p, {})[cid] = state
    released = []
    if not todo:
        return released
    with locked(d):
        for p, cards in todo.items():
            data = load(p)  # re-read: kanban-main may have released or dropped it meanwhile
            changed = False
            for cid, state in cards.items():
                entry = data.get(cid)
                if isinstance(entry, dict) and entry.get("state") == "running":
                    entry.update(state=state, released_by="kanban-sync", ended=utc_now())
                    released.append((os.path.basename(p)[: -len(SUFFIX)], cid, state))
                    changed = True
            if changed:
                save(p, data)
    return released


def counts():
    return {os.path.basename(p)[: -len(SUFFIX)]: running(load(p))
            for p in sorted(glob.glob(os.path.join(str(config.state_dir()), "*" + SUFFIX)))}


def get(url):
    with urllib.request.urlopen(config.board_url().rstrip("/") + url, timeout=10) as r:
        return json.load(r)


def caps():
    """(total_cap, {slug: cap}, default_cap) read from the board; built-in defaults if it is unreachable."""
    try:
        s = get("/api/settings")
        total, default = int(s["max_workers_total"]), int(s["max_workers_per_project"])
        per = {slugify(p["name"]): int(p["max_workers"])
               for p in get("/api/projects")["projects"] if p.get("max_workers") is not None}
        return total, per, default
    except Exception as e:
        print(f"kanban: board caps unavailable ({e}), using built-in defaults", file=sys.stderr)
        return config.FALLBACK_TOTAL, {}, config.FALLBACK_PER_PROJECT


def board_projects():
    """Active board projects: not archived, not in KANBAN_AUTOPILOT_EXCLUDE."""
    return [p for p in get("/api/projects")["projects"]
            if not p.get("archived") and p["id"] not in config.exclude_projects()]


def approved_cards(board_id):
    return get(f"/api/board?project_id={board_id}")["tasks"].get("approved", [])


def card_rank(c):
    return RANK.get(c.get("priority"), 2), c.get("moved_at") or ""


def project_priority(p):
    """A board project's priority: high | normal | low (anything else counts as normal)."""
    return p.get("priority") if p.get("priority") in PROJECT_RANK else "normal"


def problem(repo, se):
    """Why the autopilot can't start a worker on this repo ("" when it can)."""
    if not repo or not os.path.isdir(repo):
        return "board project has no repo path"
    if os.path.realpath(repo) not in se:
        return "repo not registered in super.engineering"
    return ""


def queue():
    """Every Approved card in pick order: project priority (high > normal > low), then card priority,
    then oldest. Each row carries its project's `problem`, as `projects` does."""
    rows, se = [], None
    for p in board_projects():
        cards = approved_cards(p["id"])
        if not cards:
            continue
        if se is None:
            se = se_projects()
        prio, why = project_priority(p), problem(p.get("path") or "", se)
        for c in cards:
            rows.append({"card": c["id"], "title": c.get("title", ""),
                         "priority": c.get("priority") or "normal", "moved_at": c.get("moved_at") or "",
                         "slug": slugify(p["name"]), "board_id": p["id"],
                         "project_priority": prio, "problem": why})
    rows.sort(key=lambda r: (PROJECT_RANK[r["project_priority"]], *card_rank(r)))
    return rows


def high_candidates():
    """Slugs of the high-priority projects with Approved cards and a repo the autopilot can start on
    (the same test as the `problem` of `projects`). Reads the board and super.engineering, so `claim`
    calls it before it takes the slot lock; [] when the board is down."""
    try:
        found = [(slugify(p["name"]), p["path"]) for p in board_projects()
                 if project_priority(p) == "high" and os.path.isdir(p.get("path") or "")
                 and approved_cards(p["id"])]
    except Exception as e:
        print(f"kanban: high-priority projects unavailable ({e}), no slot held", file=sys.stderr)
        return []
    se = se_projects() if found else {}
    return [s for s, path in found if os.path.realpath(path) in se]


def held_slots(slug, run, candidates):
    """Slugs of the high-priority projects a claim on `slug` must leave a slot for: the `candidates`
    (see high_candidates) with no worker running in `run`. None when `slug` is itself such a project
    (they compete on pick order). No I/O: safe under the slot lock."""
    waiting = [s for s in candidates if not run.get(s)]
    return [] if slug in waiting else waiting


def se_projects():
    """realpath of each primary checkout -> super.engineering project id."""
    try:
        out = subprocess.run([config.se_bin(), "workspace", "list", "--json"], capture_output=True, text=True, timeout=20,
                             env=config.subprocess_env()).stdout
        data = json.loads(out)
    except Exception:
        return {}
    found = {}

    def walk(o):
        if isinstance(o, dict):
            if o.get("is_primary") and o.get("path") and o.get("project_id"):
                found[os.path.realpath(o["path"])] = o["project_id"]
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    walk(data)
    return found


def target_branch(repo):
    try:
        ref = subprocess.run(["git", "-C", repo, "symbolic-ref", "--short", "refs/remotes/origin/HEAD"],
                             capture_output=True, text=True, check=True,
                             env=config.subprocess_env(), timeout=sync.TIMEOUT).stdout.strip()
        return ref.split("/", 1)[1]
    except Exception:
        return "main"


def projects(proj_caps, default_cap):
    se = se_projects()
    run = counts()
    rows = []
    for p in board_projects():
        slug = slugify(p["name"])
        repo = p.get("path") or ""
        prio = project_priority(p)
        approved = approved_cards(p["id"])
        best = (PROJECT_RANK[prio], *min((card_rank(c) for c in approved), default=(9, "")))
        rows.append({
            "board_id": p["id"], "name": p["name"], "slug": slug, "repo": repo,
            "se_project": se.get(os.path.realpath(repo), "") if repo else "",
            "target": target_branch(repo) if repo and os.path.isdir(repo) else "",
            "approved": len(approved), "running": len(run.get(slug, [])),
            "cap": proj_caps.get(slug, default_cap), "project_priority": prio,
            "problem": problem(repo, se), "_rank": best,
        })
    rows.sort(key=lambda r: r["_rank"])
    for r in rows:
        del r["_rank"]
    return rows


def summary(proj_caps=None, default_cap=None, total_cap=None):
    """What `projects --json` prints."""
    if total_cap is None:
        total_cap, proj_caps, default_cap = caps()
    rows = projects(proj_caps, default_cap)
    total = sum(len(v) for v in counts().values())
    return {"projects": rows, "running_total": total, "max_workers_total": total_cap,
            "max_workers_per_project": default_cap, "free": max(0, total_cap - total)}


def _mark(r):
    """HIGH / LOW before a row's text; nothing for a normal project."""
    return "" if r["project_priority"] == "normal" else r["project_priority"].upper() + " "


def main(argv):
    if len(argv) < 2 or argv[1] in ("-h", "--help"):
        print(__doc__)
        return 0 if len(argv) >= 2 else 2
    cmd, args = argv[1], argv[2:]
    total_cap, proj_caps, default_cap = caps()

    if cmd == "projects":
        info = summary(proj_caps, default_cap, total_cap)
        rows, total = info["projects"], info["running_total"]
        if "--json" in args:
            print(json.dumps(info, indent=2))
        else:
            for r in rows:
                print(f"{r['slug']:<14} {_mark(r)}board={r['board_id']:<12} "
                      f"approved={r['approved']:<3} running={r['running']}/{r['cap']} "
                      f"target={r['target'] or '-':<7} se={r['se_project'] or '-'}  {r['repo']}"
                      + (f"  !! {r['problem']}" if r["problem"] else ""))
            print(f"total: {total}/{total_cap} running, {max(0, total_cap - total)} free")
        return 0

    if cmd == "queue":
        rows = queue()
        if "--json" in args:
            print(json.dumps({"queue": rows}, indent=2))
        else:
            for r in rows:
                print(f"{r['slug']:<14} {r['card']:<7} {r['priority']:<8} {_mark(r)}{r['title']}"
                      + (f"  !! {r['problem']}" if r["problem"] else ""))
            if not rows:
                print("no Approved cards")
        return 0

    # The board and super.engineering are read before the lock, so a slow board never holds it.
    candidates = high_candidates() if cmd == "claim" and os.environ.get("KANBAN_LEGACY") != "1" else []
    with locked():
        if cmd == "status":
            c = counts()
            total = sum(len(v) for v in c.values())
            for slug, cards in c.items():
                print(f"{slug}: {len(cards)}/{proj_caps.get(slug, default_cap)} running {' '.join(cards)}".rstrip())
            print(f"total: {total}/{total_cap} running, {max(0, total_cap - total)} free")
            return 0
        if len(args) < 2:
            print(__doc__)
            return 2
        slug, card = args[0], args[1]
        p = state_path(slug)
        d = load(p)
        if cmd == "claim":
            if os.environ.get("KANBAN_LEGACY") == "1":
                print("no slot: per-project main agents are retired. The single kanban-main agent in "
                      f"{config.root()} takes new cards now. Finish your in-flight workers, release their slots, then stop.")
                return 3
            if d.get(card, {}).get("state") == "running":
                print(f"{card} already holds a slot")
                return 0
            c = counts()
            total = sum(len(v) for v in c.values())
            mine = len(c.get(slug, []))
            proj_cap = proj_caps.get(slug, default_cap)
            if total >= total_cap:
                print(f"no slot: {total}/{total_cap} workers running across all boards")
                return 3
            if mine >= proj_cap:
                print(f"no slot: {mine}/{proj_cap} workers running on {slug}")
                return 3
            held = held_slots(slug, c, candidates)
            if total + len(held) >= total_cap:
                print(f"no slot: {total}/{total_cap} workers running, the rest held for high-priority "
                      f"project(s) {', '.join(held)}")
                return 3
            d[card] = {"label": card, "started": utc_now(), "state": "running", "owner": config.LABEL}
            save(p, d)
            print(f"claimed {card} on {slug} ({total + 1}/{total_cap} total, {mine + 1}/{proj_cap} here)")
            return 0
        if card not in d:
            print(f"{card} not found in {os.path.basename(p)}")
            return 1
        if cmd == "set":
            for kv in args[2:]:
                k, _, v = kv.partition("=")
                d[card][k] = v
        elif cmd == "release":
            if len(args) < 3 or args[2] not in ("done", "blocked", "cancelled"):
                print("release needs a state: done | blocked | cancelled")
                return 2
            d[card]["state"] = args[2]
            d[card]["ended"] = utc_now()
        elif cmd == "drop":
            del d[card]
        else:
            print(__doc__)
            return 2
        save(p, d)
        print(f"{cmd} {card} on {slug}: ok")
        return 0
