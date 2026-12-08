"""Pure decision core of the autopilot sync: worker/CI state, question relay, per-card plan.

The decision functions are pure; the I/O adapters (Board, Se, Gh) and run_once sit below them.
"""
from __future__ import annotations

import glob
import hashlib
import json
import logging
import os
import posixpath
import re
import subprocess
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import UTC, datetime

from kanban_ui.autopilot import config

log = logging.getLogger("kanban.autopilot")

MARKER = "QUESTION FOR HUMAN:"
SE_STATE_MAP = {"working": "working", "idle": "idle", "review": "idle"}
RELAY_PREFIX = "Answer from the human (via the board) to your question: "
DETAIL_MAX = 2000
CLOSED = ("done", "cancelled")
CI_FAIL = {"FAILURE", "ERROR", "CANCELLED", "TIMED_OUT"}
CI_OK = {"SUCCESS", "SKIPPED", "NEUTRAL"}
HEARTBEAT = 120  # seconds: re-PUT an unchanged status this often so the board can tell sync is alive
PR_URL_RE = re.compile(r"^https://github\.com/[^/]+/[^/]+/pull/\d+$")


def extract_question(text):
    if not text:
        return None
    lines = text.split("\n")
    for i in range(len(lines) - 1, -1, -1):
        if lines[i].startswith(MARKER):
            lines[i] = lines[i][len(MARKER):]
            return "\n".join(lines[i:]).strip()
    return None


def worker_state(agent, last_text):
    if agent is None:
        return "gone"
    raw = str(agent.get("state") or "")
    mapped = SE_STATE_MAP.get(raw)
    if mapped is None:
        low = raw.lower()
        return "approval" if ("approv" in low or "permission" in low) else "unknown"
    if mapped == "idle" and extract_question(last_text) is not None:
        return "question"
    return mapped


def ci_state(checks):
    if not checks:
        return "none"
    values = []
    for c in checks:
        v = c.get("conclusion") or c.get("state") or c.get("status") or ""
        values.append(str(v).upper())
    if any(v in CI_FAIL for v in values):
        return "failure"
    if all(v in CI_OK for v in values):
        return "success"
    return "pending"


@dataclass
class Snapshot:
    card_id: str
    card_status: str
    archived: bool
    worktree: str
    state: str
    question: str | None
    pr_url: str | None
    pr_number: int | None
    ci: str
    history: list = field(default_factory=list)
    last_text: str | None = None  # worker's full last message; keys the question episode


@dataclass
class Actions:
    put: dict | None = None
    delete: bool = False
    comments: list = field(default_factory=list)
    send: str | None = None
    notify: str | None = None
    memo: dict = field(default_factory=dict)


def _empty_memo():
    return {"pushed": None, "q_key": None, "q_at": None, "relayed": [],
            "delivered": False, "last_state": None}


def _sha1(text):
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def _cap(text, limit=DETAIL_MAX):
    if text is None or len(text) <= limit:
        return text
    return text[:limit - 1] + "…"


def _ts(value):
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def relay_text(snap, memo):
    q_at = memo.get("q_at")
    if q_at is None:
        return None, []
    since = _ts(q_at)
    done = set(memo.get("relayed") or [])
    rows = [r for r in snap.history
            if r.get("action") == "comment" and r.get("actor") == "user"
            and r.get("id") not in done and _ts(r["ts"]) > since]
    rows.sort(key=lambda r: (_ts(r["ts"]), r["id"]))
    if not rows:
        return None, []
    return "\n\n".join(r["comment"] for r in rows), [r["id"] for r in rows]


def plan_card(snap, memo, now):
    m = dict(_empty_memo(), **memo)
    m["relayed"] = list(m["relayed"])

    if snap.card_status in CLOSED or snap.archived:
        return Actions(delete=bool(m["pushed"]), memo=_empty_memo())

    acts = Actions()
    status = {
        "state": snap.state,
        "detail": _cap(snap.question) if snap.state == "question" else None,
        "worktree": posixpath.basename(snap.worktree.rstrip("/")),
        "pr_url": snap.pr_url,
        "pr_number": snap.pr_number,
        "ci": snap.ci,
    }
    digest = _sha1(json.dumps(status, sort_keys=True))
    age = None
    if m.get("pushed_at"):
        age = (_ts(now) - _ts(m["pushed_at"])).total_seconds()
    if digest != m["pushed"] or age is None or age >= HEARTBEAT:
        acts.put = status
        m["pushed"] = digest
        m["pushed_at"] = now  # the runner persists the memo only after the PUT succeeded

    if snap.state == "question" and snap.question:
        key = _sha1(snap.last_text or snap.question)
        if m["q_key"] != key:
            acts.comments.append(
                f"❓ Worker asks: {snap.question}\n\nReply in a comment to answer.")
            m.update(q_key=key, q_at=now, relayed=[], delivered=False)
        if not m["delivered"]:
            text, ids = relay_text(snap, m)
            if text:
                acts.send = RELAY_PREFIX + text
                m["relayed"] += ids
                m["delivered"] = True
    else:
        m.update(q_key=None, q_at=None, delivered=False)

    if snap.state != m["last_state"]:
        if snap.state == "question":
            acts.notify = f"{snap.card_id}: worker asks a question"
        elif snap.state == "approval":
            acts.notify = f"{snap.card_id}: worker needs approval"
    m["last_state"] = snap.state

    acts.memo = m
    return acts


# ---------------------------------------------------------------- I/O adapters

ACTOR = "agent:kanban-sync"
TIMEOUT = 20
NOT_DELIVERED = "not delivered: the worker is no longer waiting"
SENT = "↪ sent to the worker"


class Board:
    def __init__(self, base):
        self.base = base.rstrip("/")

    def _req(self, method, path, body=None):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.base + path, data=data, method=method)
        req.add_header("Content-Type", "application/json")
        if method != "GET":
            req.add_header("X-Kanban-Actor", ACTOR)
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            raw = r.read()
        return json.loads(raw) if raw else None

    def task(self, cid):
        return self._req("GET", f"/api/tasks/{cid}?history_limit=0")

    def history(self, cid):
        return (self._req("GET", f"/api/tasks/{cid}/history?limit=100") or {}).get("items", [])

    def put_status(self, cid, status):
        self._req("PUT", f"/api/tasks/{cid}/agent-status", status)

    def delete_status(self, cid):
        try:
            self._req("DELETE", f"/api/tasks/{cid}/agent-status")
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise

    def comment(self, cid, text):
        self._req("POST", f"/api/tasks/{cid}/comment", {"text": text})

    def projects(self):
        return (self._req("GET", "/api/projects") or {}).get("projects", [])


class Se:
    """super.engineering CLI. not_found means no live workspace; every other failure raises."""

    def _run(self, *args):
        p = subprocess.run([config.se_bin(), *args, "--output", "json"], capture_output=True,
                           text=True, timeout=TIMEOUT, env=config.subprocess_env())
        try:
            data = json.loads(p.stdout)
        except ValueError:
            data = None
        if p.returncode != 0:
            err = (data or {}).get("error") or {}
            if err.get("code") == "not_found":
                return None
            raise RuntimeError(f"se {' '.join(args[:2])} failed ({p.returncode}): "
                               f"{(p.stderr or p.stdout)[:200]}")
        if not isinstance(data, dict):
            raise RuntimeError("se returned non-JSON output")
        return data

    def probe(self, worktree):
        """Raise unless `se` runs and answers with JSON; any JSON reply (even an error) counts."""
        p = subprocess.run([config.se_bin(), "agents", "list", "--worktree", worktree, "--output", "json"],
                           capture_output=True, text=True, timeout=TIMEOUT, env=config.subprocess_env())
        try:
            data = json.loads(p.stdout)
        except ValueError:
            raise RuntimeError(f"se gave no JSON (exit {p.returncode}): {p.stderr[:200]}")
        if not isinstance(data, dict):
            raise RuntimeError("se gave non-object JSON")
        return True

    def agent(self, worktree, target):
        """The worker agent in `worktree`: the one with id `target`, else the claude agent.

        super.engineering ids expire when the app restarts (the conversation resumes in a new
        terminal). Each card has its own worktree, so a target that matches nothing falls back to
        the worktree's claude agent, but only when it is the sole one: never a guess.
        """
        data = self._run("agents", "list", "--worktree", worktree)
        if data is None:
            return None
        agents = (data.get("response") or {}).get("agents") or []
        claude = [a for a in agents if a.get("provider_key") == "claude"]
        if not target:
            return claude[0] if claude else None
        for a in agents:
            if a.get("stable_target_id") == target:
                return a
        return claude[0] if len(claude) == 1 else None

    def last_text(self, worktree, target_id):
        data = self._run("agent", "read", "--worktree", worktree, "--to", "id:" + target_id,
                         "--last", "1")
        if data is None:
            return None
        targets = (data.get("response") or {}).get("targets") or []
        msgs = (targets[0].get("messages") or []) if targets else []
        return msgs[-1].get("text") if msgs else None

    def send(self, worktree, target_id, text):
        return self._run("agent", "send", "--worktree", worktree, "--to", "id:" + target_id,
                         "--prompt", text) is not None


class Gh:
    def __init__(self):
        self._token = None

    def _env(self):
        env = config.subprocess_env()
        if self._token is None:
            p = subprocess.run(["gh", "auth", "token", "--user", config.gh_user()],
                               capture_output=True, text=True, timeout=TIMEOUT, env=config.subprocess_env())
            self._token = p.stdout.strip() if p.returncode == 0 else ""
        if self._token:
            env["GH_TOKEN"] = self._token
        return env

    def _gh(self, args, cwd=None):
        p = subprocess.run(["gh", *args], capture_output=True, text=True, timeout=TIMEOUT,
                           env=self._env(), cwd=cwd)
        if p.returncode != 0:
            raise RuntimeError(f"gh {args[0]} {args[1]} failed: {p.stderr[:200]}")
        return json.loads(p.stdout or "null")

    def pr(self, url):
        d = self._gh(["pr", "view", url, "--json", "number,state,statusCheckRollup"])
        if not d:
            return None
        return d.get("number"), d.get("statusCheckRollup") or []

    def pr_state(self, url):
        return (self._gh(["pr", "view", url, "--json", "state"]) or {}).get("state")

    def pr_for_branch(self, worktree, branch):
        d = self._gh(["pr", "list", "--head", branch, "--json", "url", "--limit", "1"],
                     cwd=worktree)
        return d[0]["url"] if d else None


# ---------------------------------------------------------------- runner

def _load_json(path, default):
    try:
        with open(path) as f:
            d = json.load(f)
        return d if isinstance(d, type(default)) else default
    except (FileNotFoundError, ValueError):
        return default


def _save_memo(path, memos):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(memos, f, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def _tracked(state_dir):
    """{card_id: (state file path, entry)} for every slot entry that has a worktree."""
    out = {}
    for p in sorted(glob.glob(os.path.join(state_dir, "*-main-agent-state.json"))):
        for cid, e in _load_json(p, {}).items():
            if isinstance(e, dict) and e.get("worktree"):
                out[cid] = (p, e)
    return out


def _remember_target(path, state_dir, cid, entry, new):
    """Write the re-found worker's id into its slot entry, unless the entry changed meanwhile."""
    from kanban_ui.autopilot import slots  # slots imports this module
    old = entry.get("target")
    try:
        with slots.locked(state_dir):
            data = slots.load(path)
            cur = data.get(cid)
            if (isinstance(cur, dict) and cur.get("worktree") == entry.get("worktree")
                    and cur.get("target") == old):
                cur["target"] = new
                slots.save(path, data)
                log.info(f"kanban-sync: {cid}: worker re-found after a restart ({old} -> {new})")
    except Exception as e:  # noqa: BLE001  the next pass retries
        log.warning(f"kanban-sync: {cid}: cannot save the new worker id: {type(e).__name__}: {e}")


def _is_pr_url(value):
    return isinstance(value, str) and bool(PR_URL_RE.match(value))


def _pr_url(entry, card, gh):
    """First valid GitHub PR URL from the state entry, the card links, then the branch."""
    if _is_pr_url(entry.get("pr")):
        return entry["pr"]
    for link in card.get("links") or []:
        if link.get("type") == "pr" and _is_pr_url(link.get("value")):
            return link["value"]
    if entry.get("branch"):
        url = gh.pr_for_branch(entry["worktree"], entry["branch"])
        return url if _is_pr_url(url) else None
    return None


def _process(cid, entry, memo, board, se, gh, now, checkpoint, refound=None):
    """Returns (Actions, handled). handled False means the card is skipped untouched."""
    card = board.task(cid)
    status = card.get("status")
    archived = bool(card.get("archived_at"))
    wt = entry["worktree"]
    if (status in CLOSED or archived) and not memo.get("pushed"):
        return None
    if status in CLOSED or archived:
        snap = Snapshot(cid, status, archived, wt, "gone", None, None, None, "none")
        return plan_card(snap, memo, now)

    target = entry.get("target")
    agent = se.agent(wt, target)
    new_id = (agent or {}).get("stable_target_id")
    if target and new_id and new_id != target:
        if refound:
            refound(new_id)
        target = new_id
    text = se.last_text(wt, (agent or {}).get("stable_target_id") or target) if agent else None
    state = worker_state(agent, text)
    question = extract_question(text) if state == "question" else None
    pr_url, pr_number, ci = memo.get("pr_url"), memo.get("pr_number"), memo.get("ci") or "none"
    try:
        url = _pr_url(entry, card, gh)
        number, checks = None, "none"
        if url:
            res = gh.pr(url)
            if res:
                number, checks = res[0], ci_state(res[1])
        pr_url, pr_number, ci = url, number, checks
    except Exception as e:  # noqa: BLE001  gh failures leave the last known PR/CI untouched
        log.warning(f"kanban-sync: {cid}: PR lookup failed, keeping last known: {type(e).__name__}: {e}")
    history = board.history(cid) if state == "question" else []
    snap = Snapshot(cid, status, archived, wt, state, question, pr_url, pr_number, ci, history,
                    text)
    acts = plan_card(snap, memo, now)
    acts.memo.update(pr_url=pr_url, pr_number=pr_number, ci=ci)

    if acts.put:
        board.put_status(cid, acts.put)
    # Irreversible steps persist the memo right away, so a later failure cannot repeat them.
    for c in acts.comments:
        board.comment(cid, c)
        checkpoint({k: acts.memo[k] for k in ("q_key", "q_at")} | {"relayed": [], "delivered": False})
    if acts.send:
        tid = (agent or {}).get("stable_target_id") or target
        again = se.agent(wt, target)
        again_text = se.last_text(wt, tid) if again else None
        ok = (worker_state(again, again_text) == "question"
              and extract_question(again_text) == question)
        if ok and se.send(wt, tid, acts.send):
            checkpoint({k: acts.memo[k] for k in ("q_key", "q_at", "relayed", "delivered")})
            board.comment(cid, SENT)
        else:
            board.comment(cid, NOT_DELIVERED)
    acts.put, acts.comments = None, []
    return acts


def run_once(cfg, board, se, gh, memo_path, now, notify=log.info):
    memos = _load_json(memo_path, {})
    done = 0
    try:
        entries = _tracked(cfg["state_dir"])
    except Exception as e:  # noqa: BLE001
        log.warning(f"kanban-sync: cannot read state: {e}")
        return 0
    for cid, (path, entry) in entries.items():
        try:
            memo = memos.get(cid, {})
            def checkpoint(fields, cid=cid):
                memos[cid] = dict(memos.get(cid, {}), **fields)
                _save_memo(memo_path, memos)

            def refound(new, cid=cid, path=path, entry=entry):
                _remember_target(path, cfg["state_dir"], cid, entry, new)

            acts = _process(cid, entry, memo, board, se, gh, now, checkpoint, refound)
            if acts is None:
                continue
            if acts.delete:
                board.delete_status(cid)
            if acts.notify:
                notify(acts.notify)
            memos[cid] = acts.memo
            _save_memo(memo_path, memos)
            done += 1
        except Exception as e:  # noqa: BLE001
            log.warning(f"kanban-sync: {cid}: {type(e).__name__}: {e}")
    return done


# ---------------------------------------------------------------- one full pass

def run_sync() -> str:
    """One full sync pass: "synced N card(s)" or "skip: <reason>". Raises nothing."""
    try:
        base = config.board_url()
        urllib.request.urlopen(base.rstrip("/") + "/api/projects", timeout=5).read()
        Se().probe(str(config.root()))
    except Exception as e:  # noqa: BLE001
        return f"skip: board or super.engineering not reachable ({e})"
    try:
        now = datetime.now(UTC).isoformat(timespec="seconds")
        state_dir = config.state_dir()
        state_dir.mkdir(parents=True, exist_ok=True)
        cfg = {"state_dir": str(state_dir)}
        memo_path = str(state_dir / "sync-state.json")
        board, gh = Board(base), Gh()
        n = run_once(cfg, board, Se(), gh, memo_path, now, notify=_notify)
        from kanban_ui.autopilot import cleanup, slots  # both import this module
        released = slots.release_finished(board.task, str(state_dir))
        msg = f"synced {n} card(s)"
        if released:
            msg += "; released " + ", ".join(f"{cid} ({state})" for _, cid, state in released)
        try:  # after the release, and never in its way
            cleaned = cleanup.cleanup_released(board, str(state_dir), gh)
            if cleaned:
                msg += "; worktrees " + ", ".join(f"{cid} ({res})" for cid, _, res in cleaned)
        except Exception as e:  # noqa: BLE001
            log.warning(f"kanban-sync: worktree cleanup failed: {type(e).__name__}: {e}")
            msg += f"; worktree cleanup failed: {type(e).__name__}: {e}"
        return msg
    except Exception as e:  # noqa: BLE001
        return f"error: {type(e).__name__}: {e}"


def _notify(msg):
    try:
        subprocess.run(["osascript", "-e", f'display notification "{msg}" with title "Kanban"'],
                       capture_output=True, env=config.subprocess_env(), timeout=TIMEOUT)
    except Exception as e:  # noqa: BLE001
        log.warning(f"kanban-sync: notify failed: {e}")
