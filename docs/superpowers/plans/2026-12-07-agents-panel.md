# Agents Panel Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** One live panel listing `kanban-main`, every running worker across projects and the board's jobs, plus worker start time and branch on the card and its board preview (card T-314).

**Architecture:** A read-only aggregator (`kanban_ui/agents.py`) builds `GET /api/agents` from data the board already has: the autopilot slot files, `task_agent_status`, the command runner's status and the autopilot runner's status (plus the `kanban-main` state the last tick saw). The page shows a 🤖 top-bar button and a side panel fed by that endpoint, refreshed by T-315's `/ws` messages.

**Tech Stack:** FastAPI, SQLite store, vanilla JS/CSS, pytest.

**Spec:** `docs/superpowers/specs/2026-12-07-agents-panel-design.md`

## Global Constraints

- Read-only: no `se`, `gh`, `git` or other subprocess calls in `/api/agents`, `/api/board` or `GET /api/tasks/{id}`.
- Slot files: `<config.state_dir()>/<slug>-main-agent-state.json`, `slug = slots.slugify(project.name)`; only entries with `state == "running"` count. A missing or invalid file means no workers for that project. Projects the board doesn't know are skipped.
- Worktree: basename only (`Path(worktree).name`), never a full path, in every response.
- `/api/agents` stays exposed on the HTTP MCP bridge (read-only); do not add it to `_MCP_EXCLUDED`.
- Elapsed format, panel: `< 1 min` → "just now"; `< 60 min` → "N min"; `< 24 h` → "H h MM" (e.g. "1 h 05"); else "D d H h". Board chip: "42m", "1h05", "2d3h".
- Live: panel and button reload on `agent`, `jobs`, `autopilot`, `task` messages, debounced 300 ms; elapsed times re-render every 60 s client-side.
- No absolute home paths (`/Users/...`) in any tracked file. Commits as Gekkotron (`git -c user.name=Gekkotron -c user.email=60887050+Gekkotron@users.noreply.github.com commit`), message ending `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`; stage only files you changed.
- Tests: `.venv/bin/python -m pytest -q`. Tests point the state dir at `tmp_path` via `KANBAN_AUTOPILOT_ROOT` (state dir = `<root>/kanban_data`). Never restart or write to the live board on port 7777.

## Review Focus

- A slot file with a card id the store doesn't have, or a card from another project → skipped, no 500. (Task 1 `test_unknown_card_in_slot_is_skipped`.)
- Corrupt / non-dict slot file → that project contributes nothing; others still listed. (Task 1 `test_corrupt_slot_file_is_ignored`.)
- Before the first tick (`main.state` null) and with the autopilot runner not started → endpoint still answers. (Task 1 `test_agents_without_runner`.)
- Opening a card from the panel that lives in another project switches project and opens it. (Task 2, manual check in Step 3.)
- Full paths never leak (worktree basename). (Task 1 `test_worktree_is_basename`.)

---

### Task 1: Server — `/api/agents`, worker info on cards, kanban-main state

**Files:**
- Create: `kanban_ui/agents.py`
- Modify: `kanban_ui/autopilot/tick.py` (remember the `kanban-main` state `_decide` saw), `kanban_ui/autopilot/runner.py` (`status()` adds `main`), `kanban_ui/main.py` (endpoint; `worker` on `/api/board` tasks and `GET /api/tasks/{id}`), `docs/INTEGRATION.md` (endpoint row/section), `docs/openapi.yaml` only if `make openapi` changes it
- Test: `tests/test_agents.py`

**Interfaces:**
- `tick.last_main() -> dict`: `{"state": str | None, "at": str | None}` — set in `_decide` right after `se.agent_state(...)` returns (`None` state from `se` is recorded as `"missing"`); ISO UTC seconds. Untouched when the tick skipped before asking `se`.
- `AutopilotRunner.status()` gains `"main": tick.last_main()`.
- `agents.running_slots(store) -> dict[str, dict]`: task id → `{project_id, label, branch, worktree, started}` for every running slot whose card exists in that project (worktree = basename or `None`).
- `agents.overview(store, *, autopilot: dict | None, commands: dict) -> dict` returning exactly:
  `{"main": {"label", "enabled", "state", "state_at", "tick": {"last_at","last_result","last_error"}}, "workers": [...], "jobs": [...], "counts": {"workers","jobs_running","jobs_queued","needs_me"}}`.
  Worker: `{project_id, project_name, task_id, title, label, branch, worktree, started, agent}` (`agent` = `asdict(AgentStatus)` or `None`), sorted: agent state `question`/`approval` first, then `started` ascending. Job: `{project_id, task_id, title, rule, status: "running"|"queued", started_at, position}` (running first in runner order, then queued in queue order; `position` per rule as `_card_jobs` computes it; the field not applicable is `None`). `needs_me` = workers whose agent state is `question` or `approval`. `main` uses `autopilot` (runner status) or, when it is `None`, `{"label": config.LABEL, "enabled": <settings autopilot_enabled>, "state": None, "state_at": None, "tick": all None}`.
- `GET /api/agents` → `agents.overview(_store, autopilot=_autopilot.status() if _autopilot else None, commands=rules_status()["commands"])`.
- `/api/board` task dicts and `GET /api/tasks/{id}` gain `"worker": {"started", "branch", "worktree"} | None` from `running_slots`.

- [ ] **Step 1: Write failing tests** in `tests/test_agents.py` (TestClient on `main.app`, `KANBAN_AUTOPILOT_ROOT=tmp_path` via monkeypatch, slot files written to `tmp_path/"kanban_data"`):
  - `test_running_worker_listed`: project "Nidoo Web" (slug `nidoo-web`) with card T-1, slot `{"T-1": {"label": "T-1 X", "branch": "feat/x", "worktree": "/a/b/wt-1", "started": "2026-12-07T10:00:00Z", "state": "running"}}` → one worker with `project_id`, `title`, `branch == "feat/x"`, `worktree == "wt-1"`, `started`; a second entry with `"state": "done"` is not listed.
  - `test_worker_agent_status_and_sort`: two running workers; PUT agent-status `state=question` on the later-started one → it is first; `counts.needs_me == 1`, `counts.workers == 2`.
  - `test_unknown_card_in_slot_is_skipped`, `test_corrupt_slot_file_is_ignored` (file content `[1,2]` and `{not json`), `test_worktree_is_basename` (no `/` in any `worktree`).
  - `test_jobs_listed`: use the `started` fake pattern from `tests/test_review_api.py` to have one running review → `jobs[0] == {"status": "running", "rule": "review", "task_id": ..., ...}` with a `started_at`; `counts.jobs_running == 1`.
  - `test_agents_without_runner`: `main._autopilot = None` (monkeypatch) → 200, `main.state is None`.
  - `test_board_and_task_carry_worker`: the T-1 card in `/api/board` and `GET /api/tasks/T-1` has `worker.branch == "feat/x"`; a card without a slot has `worker is None`.
  - `test_tick_records_main_state` (unit, `tick._decide` with a fake `se` whose `agent_state` returns `"working"`, and one returning `None`) → `tick.last_main()["state"]` is `"working"` / `"missing"` with an `at`.
- [ ] **Step 2:** `.venv/bin/python -m pytest tests/test_agents.py -q` → fails.
- [ ] **Step 3: Implement** per Interfaces. Read each slot file once per request (no cache across requests). Look projects up once (`store.list_projects()` or equivalent), tasks via `store.get_task(id, history_limit=0)`.
- [ ] **Step 4:** `.venv/bin/python -m pytest -q` → all pass.
- [ ] **Step 5: Commit** `feat(agents): /api/agents and worker info on cards`.

---

### Task 2: Client — 🤖 button, Agents panel, card info

**Files:**
- Modify: `kanban_ui/static/index.html` (button in `.topbar__actions` before `#btn-settings`; panel markup), `kanban_ui/static/app.js`, `kanban_ui/static/styles.css`

**Interfaces:**
- Consumes: Task 1's `GET /api/agents`, `task.worker`, `task.agent`; T-315's `onLiveMessage` / `scheduleBoardReload` debounce pattern.
- Produces (`app.js`): `loadAgents()`, `renderAgentsButton(data)`, `renderAgentsPanel(data)`, `openAgentsPanel()`, `closeAgentsPanel()`, `elapsedLong(iso)`, `elapsedShort(iso)`.

Copy: button `title`/`aria-label` "Running agents"; text "🤖 N" (N = `counts.workers + counts.jobs_running + (main.state === "working" ? 1 : 0)`); class `is-needs-me` (amber) when `counts.needs_me > 0`. Panel heading "Agents"; sections "kanban-main", "Workers", "Board jobs"; empty texts "No worker running", "No board job". kanban-main row: state (or "not checked yet"), "checked <time>", last tick result, last error in red. Worker row: project name · card id · title · agent state icon (reuse `AGENT_ICON`) · elapsed since `started` · PR chip (reuse `CI_ICON`) · first line of a question. Job row: project · card id · title · "🔍 review" / rule · "running N min" or "queued #P". Worker section in the card modal: rows "Started" (`localTime(started)` + " (" + elapsed + " ago)") and "Branch" (`<code>`). Board card: chip `chip--elapsed` with `elapsedShort(worker.started)` after the agent chips, `title` "Worker running since <localTime>".

- [ ] **Step 1: Implement.** Panel: a right-side dialog using the Settings dialog's classes; Escape and the close button close it (and call `catchUpBoard()` like the other closes). A row click closes the panel, switches project when `row.project_id !== state.projectId` (reuse the project switch the sidebar uses), then `openTaskModal(task_id)`. `loadAgents()` runs at startup and on `agent`/`jobs`/`autopilot`/`task` live messages (300 ms debounce, separate timer from the board's), plus during the 10 s disconnected poll; while the panel is open, re-render elapsed times every 60 s.
- [ ] **Step 2:** `node --check kanban_ui/static/app.js`; `.venv/bin/python -m pytest -q` → pass.
- [ ] **Step 3: Throwaway board** on port 7790 (`KANBAN_DB`, `KANBAN_RULES_FILE` `{"rules":[]}`, `KANBAN_INBOX_DIR`, `KANBAN_WEBHOOKS_FILE`, `KANBAN_AUTOPILOT_ROOT` all in a scratch dir, `KANBAN_PORT=7790`). Create two projects with one card each, write one running slot file per project, PUT `state=question` on one. With headless Chrome over CDP (`--headless=new --remote-debugging-port`, throwaway `--user-data-dir`; a Python `websockets` CDP client, as the controller's smoke script did) check: the button reads "🤖 2" with `is-needs-me`; the panel lists both workers, question first; clicking the other project's row opens that card in that project; the card's Worker section shows Started and Branch; the board card has the elapsed chip. Stop the server and Chrome.
- [ ] **Step 4: Commit** `feat(ui): agents panel and worker run time on cards`.
