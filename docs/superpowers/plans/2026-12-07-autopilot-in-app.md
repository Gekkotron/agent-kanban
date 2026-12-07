# Autopilot Inside the Board Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Run the autopilot's hourly tick and 60 s sync inside the board server, behind an off-by-default switch, so the separate `Kanban/` folder, its super.engineering project and its two launchd jobs can be retired.

**Architecture:** Move `Kanban/`'s code into a `kanban_ui/autopilot/` package (config, sync, slot CLI, tick, runner, brief). An `AutopilotRunner` task started in `lifespan` calls the blocking tick/sync functions through `asyncio.to_thread`. A new `autopilot_enabled` setting, two endpoints and an Autopilot section in ⚙ Settings control and show it.

**Tech Stack:** Python 3.12, FastAPI, asyncio, SQLite, vanilla JS, pytest.

**Spec:** `docs/superpowers/specs/2026-12-07-autopilot-in-app-design.md`

## Global Constraints

- Source of the moved code: `agent-kanban/Kanban/` (a separate, untracked git repo). Copy from it; never modify or delete anything in it.
- `kanban-main` label, `kanban_data/` state files (`<slug>-main-agent-state.json`, `sync-state.json`), slot CLI commands, output and exit codes (0 ok, 3 no slot, 1 not found, 2 usage) stay exactly as in `Kanban/bin/kanban`.
- Repo root = `Path(kanban_ui.__file__).resolve().parent.parent`, overridable by env `KANBAN_AUTOPILOT_ROOT`. `se` binary: env `KANBAN_SE_BIN`, default `~/.super.engineering/bin/se` (expanded). `gh` user: env `KANBAN_GH_USER`, default `Gekkotron`. Excluded board project ids: env `KANBAN_AUTOPILOT_EXCLUDE`, comma-separated, default empty. Fallback caps when the board doesn't answer: total 4, per project 2.
- Every autopilot subprocess (`se`, `gh`, `git`, `osascript`) runs with `PATH=<dir of se binary>:/opt/homebrew/bin:/usr/bin:/bin` on top of the current environment.
- Board URL for the autopilot's own HTTP calls: `http://{KANBAN_HOST or 127.0.0.1}:{KANBAN_PORT or 7777}` (same as `kanban_ui/review/__init__.py::_board_url`; reuse it, don't copy it).
- `autopilot_enabled` defaults to off. With it off, the server behaves exactly as before.
- Intervals: sync 60 s, tick 3600 s; a tick also runs at startup when enabled, and right after the switch turns on.
- No blocking call on the event loop: tick and sync run through `asyncio.to_thread`.
- Commits as Gekkotron: `git -c user.name=Gekkotron -c user.email=60887050+Gekkotron@users.noreply.github.com commit …`, message ending with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Stage only the files you changed; `Kanban/`, `.superpowers/`, `.mcp.json`, `CLAUDE.md` are untracked and stay out.
- Tests: `.venv/bin/python -m pytest -q`. A live board server on port 7777 runs from this folder: never restart or stop it, never run the real tick against it.

## Review Focus

- `se` or `gh` missing / timing out: the tick returns a "skip: …" result and the runner records `last_error`; the server and the other loop keep going. (Task 2 `test_tick_se_unreachable`, Task 3 `test_runner_survives_failures`.)
- Switch off → no `se`/`gh` call at all, including at startup. (Task 3 `test_runner_off_does_nothing`.)
- Two ticks never overlap (a manual Tick now during a scheduled tick → 409). (Task 3 `test_tick_now_conflict`.)
- The brief and prompts no longer mention `Kanban/`, and `scripts/kanban` works from any cwd. (Task 1 `test_brief_paths`, `test_scripts_kanban_from_other_cwd`.)
- Board paused → tick skipped, sync still runs. (Task 3 `test_runner_paused_skips_tick_only`.)

---

### Task 1: Move the sync, the slot tool and the brief into `kanban_ui/autopilot/`

**Files:**
- Create: `kanban_ui/autopilot/__init__.py`, `config.py`, `sync.py` (from `Kanban/kanban_sync.py`), `slots.py` (from `Kanban/bin/kanban`), `__main__.py`
- Create: `kanban_ui/autopilot/brief/MAIN_AGENT.md`, `first-message.md`, `tick-message.md` (from `Kanban/MAIN_AGENT.md`, `Kanban/prompts/*.md`)
- Create: `scripts/kanban` (executable bash wrapper)
- Create: `tests/autopilot/__init__.py`, `tests/autopilot/test_sync.py` (from `Kanban/tests/test_kanban_sync.py`), `tests/autopilot/test_slots.py` (from `Kanban/tests/test_kanban_caps.py`, plus new tests)

**Interfaces:**
- Produces (`kanban_ui/autopilot/config.py`): `LABEL = "kanban-main"`, `root() -> Path`, `state_dir() -> Path` (= `root() / "kanban_data"`), `se_bin() -> str`, `gh_user() -> str`, `exclude_projects() -> set[str]`, `board_url() -> str`, `subprocess_env() -> dict[str, str]`, `FALLBACK_TOTAL = 4`, `FALLBACK_PER_PROJECT = 2`, `brief_path(name: str) -> Path`.
- Produces (`sync.py`): the same public names as `kanban_sync.py` (`run_once`, `Board`, `Se`, `Gh`, `plan_card`, …) with `SE_BIN`/`gh` user/`print` replaced by `config` calls and the `kanban.autopilot` logger; plus `run_sync() -> str` — one full pass (the body of `bin/kanban-sync`'s `main()` minus the lock and log file): returns `"synced N card(s)"` or `"skip: <reason>"`; raises nothing.
- Produces (`slots.py`): `main(argv: list[str]) -> int` (same CLI as `bin/kanban`), `caps()`, `projects(...)`, `summary() -> dict` (what `projects --json` prints: `projects`, `running_total`, `max_workers_total`, `max_workers_per_project`, `free`). `python -m kanban_ui.autopilot <args>` calls `slots.main`.

- [ ] **Step 1: Port the tests first.** Copy both test files into `tests/autopilot/`, change imports to `kanban_ui.autopilot.sync` / `kanban_ui.autopilot.slots` (no more `SourceFileLoader`), and add:
  - `test_brief_paths`: none of the three brief files contains `"Kanban/"`; `MAIN_AGENT.md` contains `"scripts/kanban"`.
  - `test_scripts_kanban_from_other_cwd`: `subprocess.run([<repo>/scripts/kanban, "--help"], cwd=tmp_path)` exits 0 and prints `claim`.
  - `test_config_env_overrides(monkeypatch)`: `KANBAN_AUTOPILOT_ROOT`, `KANBAN_SE_BIN`, `KANBAN_GH_USER`, `KANBAN_AUTOPILOT_EXCLUDE="a, b"` are honoured (`exclude_projects() == {"a", "b"}`); `subprocess_env()["PATH"]` starts with the se binary's directory.
  - `test_run_sync_skips_when_se_unreachable(monkeypatch)`: with `Se.probe` raising, `run_sync()` returns a string starting with `"skip:"`.
Also add `KANBAN_AUTOPILOT_ROOT`, `KANBAN_SE_BIN`, `KANBAN_AUTOPILOT_EXCLUDE` to the env vars `tests/conftest.py` pops for isolation.
- [ ] **Step 2:** `.venv/bin/python -m pytest tests/autopilot -q` → fails (module missing).
- [ ] **Step 3: Implement** by copying and adapting. Rewrite the brief's paths: `kanban` means `<repo>/scripts/kanban`; the tab lives in the repo root; first-message and tick-message point at `kanban_ui/autopilot/brief/MAIN_AGENT.md`. `scripts/kanban` resolves its own directory and execs `<repo>/.venv/bin/python -m kanban_ui.autopilot "$@"`. State paths come from `config.state_dir()`, read at call time (tests point it at `tmp_path` through `KANBAN_AUTOPILOT_ROOT`).
- [ ] **Step 4:** `.venv/bin/python -m pytest -q` → all pass.
- [ ] **Step 5: Commit** `feat(autopilot): move sync, slot tool and brief into the board`.

---

### Task 2: The tick, in Python

**Files:**
- Create: `kanban_ui/autopilot/tick.py`
- Test: `tests/autopilot/test_tick.py`

**Interfaces:**
- Consumes: Task 1's `config`, `slots.summary()`, `brief_path()`.
- Produces: `run_tick(force: bool = False, *, se: TickSe | None = None, summary: Callable[[], dict] | None = None, notify: Callable[[str], None] | None = None) -> str` and `class TickSe` with `agent_state(worktree: str, label: str) -> str | None` (None = no such agent; raises `RuntimeError` when `se` fails), `open_tab(worktree: str, label: str, prompt: str) -> None`, `send(worktree: str, label: str, prompt: str) -> None`. Defaults: real `se` via `subprocess` with `config.subprocess_env()`, `slots.summary`, and a macOS notification via `osascript`.

Decisions, from `Kanban/bin/kanban-tick.sh` steps 1–2 (no lock: the runner prevents overlap; no 10-minute wait):
- summary fails → `"skip: board not reachable (<error>)"`.
- approved cards (projects without `problem`) == 0 and running == 0 and not `force` → `"skip: nothing to do (approved=0 running=0)"`.
- `agent_state` raises → `"skip: super.engineering not reachable (<error>)"`.
- `None` → `open_tab(root, LABEL, <first-message.md>)`, `notify("kanban-main started (<n> approved cards).")` → `"opened kanban-main (approved=<n>)"`.
- `"idle"` → `send(root, LABEL, <tick-message.md>)` → `"tick sent (approved=<n> running=<r> free=<f>)"`; `send` failing → `"send failed: <error>"`.
- any other state `s` → `"skip: kanban-main is <s>"`.
- The `se` command lines are the script's: `agents list --worktree <root> --output json` (agent found by `label`, state from `state`, empty → `"unknown"`), `layout run tabs --worktree <root> --standalone --provider claude --label <LABEL> --prompt <text> --output json` (no `--prefill`: the first message is submitted on launch), `agent send --worktree <root> --to label:<LABEL> --prompt <text> --output json`.

- [ ] **Step 1: Write failing tests** with a fake `TickSe` and fake `summary`: `test_tick_nothing_to_do`, `test_tick_force_runs_anyway`, `test_tick_opens_missing_agent` (open_tab called with the first-message text; notify called once), `test_tick_sends_when_idle` (send called with the tick-message text), `test_tick_skips_busy_agent` (`"working"` → result `"skip: kanban-main is working"`, no send), `test_tick_se_unreachable`, `test_tick_board_unreachable`, `test_tick_ignores_projects_with_problem` (approved only on a project with `problem` → nothing to do), `test_real_se_command_lines` (patch `subprocess.run`, assert the three argv lists above and that `env["PATH"]` comes from `config.subprocess_env()`).
- [ ] **Step 2:** `.venv/bin/python -m pytest tests/autopilot/test_tick.py -q` → fails.
- [ ] **Step 3: Implement `tick.py`.**
- [ ] **Step 4:** `.venv/bin/python -m pytest -q` → all pass.
- [ ] **Step 5: Commit** `feat(autopilot): port the hourly tick to Python`.

---

### Task 3: Runner, switch and API

**Files:**
- Create: `kanban_ui/autopilot/runner.py`
- Modify: `kanban_store/store.py` (`SETTINGS_KEYS` + default `autopilot_enabled: 0`)
- Modify: `kanban_ui/main.py` (`SettingsUpdate`, `GET/PATCH /api/settings`, `lifespan`, two new endpoints, `_MCP_EXCLUDED`)
- Modify: `docs/INTEGRATION.md` (endpoint rows), `docs/openapi.yaml` (`make openapi`)
- Test: `tests/autopilot/test_runner.py`, `tests/test_settings_api.py`

**Interfaces:**
- Consumes: `tick.run_tick`, `sync.run_sync`, `rules_mod._status["paused"]` (the ⏸ state).
- Produces:
  - `class AutopilotRunner(store, *, tick_fn=run_tick, sync_fn=run_sync, tick_every=3600.0, sync_every=60.0)` with `async run()`, `stop()`, `status() -> dict` (`{"enabled": bool, "tick": {"last_at", "last_result", "last_error", "running"}, "sync": {…same}}`, times ISO-8601 or null), `async tick_now() -> str` (raises `AutopilotBusy` when a tick is running, `AutopilotOff` when disabled), `wake()` (called after the switch turns on: runs a tick soon).
  - Store: `get_settings()["autopilot_enabled"]` is `0|1`. API: `GET /api/settings` returns `autopilot_enabled` as a JSON bool; `PATCH /api/settings` accepts `autopilot_enabled: StrictBool`; turning it from off to on calls `runner.wake()`.
  - `GET /api/autopilot/status` → `runner.status()`; `POST /api/autopilot/tick` → `{"result": str}`, 409 on `AutopilotBusy`/`AutopilotOff`. Both, and non-GET `/api/settings`, are in `_MCP_EXCLUDED`.
  - Behaviour: while disabled, neither function is ever called. A function raising is caught: `last_error` set, `last_result` = `"error: <msg>"`; a result starting with `"skip:"` that names an unreachable service also sets `last_error`. While paused, ticks are skipped (`last_result` = `"skip: automation paused"`) and syncs still run.

- [ ] **Step 1: Write failing tests.** `tests/autopilot/test_runner.py` (fake `tick_fn`/`sync_fn` recording calls, intervals of 0.05 s, `asyncio` tests like existing async tests in `tests/test_rules.py`): `test_runner_off_does_nothing`, `test_runner_on_ticks_at_start_and_syncs`, `test_wake_runs_tick`, `test_runner_paused_skips_tick_only`, `test_runner_survives_failures` (tick_fn raising → status has `last_error`, next sync still runs), `test_tick_now_conflict` (slow tick_fn running → `tick_now` raises `AutopilotBusy`), `test_tick_now_off` (`AutopilotOff`). `tests/test_settings_api.py`: `test_autopilot_enabled_default_false`, `test_autopilot_enabled_rejects_non_bool` (`1`, `"true"` → 422), `test_autopilot_status_endpoint`, `test_autopilot_tick_endpoint_off_is_409`, `test_autopilot_endpoints_hidden_from_mcp`. The API tests must replace the app's runner functions with fakes (never call the real `se`).
- [ ] **Step 2:** run them → fail.
- [ ] **Step 3: Implement** per Interfaces; `lifespan` creates the runner with the defaults, starts `run()` with the other tasks and stops it on shutdown; keep the runner reachable for the endpoints (module-level, like `_feed`). Tests must be able to build the app without a real tick or sync ever running (the switch defaults to off; test fixtures reset it).
- [ ] **Step 4:** `.venv/bin/python -m pytest -q` → all pass; `make openapi`.
- [ ] **Step 5: Commit** `feat(autopilot): run tick and sync inside the board`.

---

### Task 4: Autopilot section in ⚙ Settings, and the cutover doc

**Files:**
- Modify: `kanban_ui/static/index.html`, `kanban_ui/static/app.js`, `kanban_ui/static/styles.css` (only if needed)
- Modify: `README.md` (an "Autopilot" section with the cutover steps)

**Interfaces:**
- Consumes: `GET/PATCH /api/settings` (`autopilot_enabled`), `GET /api/autopilot/status`, `POST /api/autopilot/tick`.

Copy: section title **Autopilot**; switch label **Run the autopilot** with hint "Hourly tick for the kanban-main agent and a 60 s sync of worker status to the cards. Needs super.engineering and gh."; lines **Last tick:** `<local time> — <last_result>` and **Last sync:** `<local time> — <last_result>` ("never" when null); the last error in the existing error colour when not null; button **Tick now** (disabled while off or while a tick runs; toasts the result or the 409 `detail`). The status refreshes every 5 s while the dialog is open.

README cutover, in this order: (1) stop and remove the old jobs: `launchctl bootout gui/$(id -u)/com.gekkotron.kanban-main`, same for `com.gekkotron.kanban-sync`, `rm ~/Library/LaunchAgents/com.gekkotron.kanban-{main,sync}.plist`; (2) restart the board, turn **Run the autopilot** on; (3) close the old `kanban-main` tab; the first tick opens a new one in the `agent-kanban` project and it starts on its own; (4) remove the `Kanban` project from super.engineering and delete the folder. Plus: `scripts/kanban --help`, and that logs are in the board's log (`kanban.autopilot`).

- [ ] **Step 1:** Implement the section and its handlers (reuse the Settings dialog's existing load/save; the switch PATCHes immediately on change).
- [ ] **Step 2:** `node --check kanban_ui/static/app.js` → no output; `.venv/bin/python -m pytest -q` → pass.
- [ ] **Step 3:** Throwaway board (`KANBAN_DB=<scratch>/tasks.db KANBAN_RULES_FILE=<scratch>/rules.json KANBAN_INBOX_DIR=<scratch>/inbox KANBAN_WEBHOOKS_FILE=<scratch>/webhooks.json KANBAN_PORT=7790 KANBAN_AUTOPILOT_ROOT=<scratch> .venv/bin/python -m kanban_ui`, `{"rules":[]}` in rules.json): `curl` shows `GET /api/autopilot/status` with `enabled:false`, `POST /api/autopilot/tick` → 409, and `GET /` contains the section's ids. Leave the switch off; stop the server.
- [ ] **Step 4: Commit** `feat(ui): autopilot switch and status in settings`.
