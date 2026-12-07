# Agent Limits Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Set the worker caps (total, default per project, per-project override) and the number of reviews running at once from the board, with the review limit applied live.

**Architecture:** Store the three board-wide limits in a new `settings` table and the per-project override in `projects.max_workers` (schema v8). The FastAPI server exposes them (`/api/settings`, `PATCH /api/projects/{id}`) and pushes the review limit into the in-memory `CommandRunner`. The static UI edits them; the autopilot CLI (`Kanban/bin/kanban`, outside this repo) reads them from the board.

**Tech Stack:** Python 3.12, SQLite, FastAPI + pydantic v2, vanilla JS, pytest.

**Spec:** `docs/superpowers/specs/2026-12-07-agent-limits-design.md`

## Global Constraints

- Defaults: `max_workers_total` 4, `max_workers_per_project` 2, `max_reviewers` = `int(KANBAN_REVIEW_MAX_CONCURRENT)` if that env var is set, else 1 (used only while no value is stored).
- Every limit, including `projects.max_workers`, is an integer from 1 to 20. Outside that range: HTTP 422, nothing stored.
- `projects.max_workers` NULL = use `max_workers_per_project`.
- Lowering a limit never cancels anything: running workers and reviews finish; only new ones wait.
- Commits as Gekkotron: `git -c user.name=Gekkotron -c user.email=60887050+Gekkotron@users.noreply.github.com commit …`, message ending with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Run tests with `.venv/bin/python -m pytest`.

## Review Focus

- `PATCH /api/projects/{id}` with only `{"name": "x"}` must leave `max_workers` untouched; `{"max_workers": null}` clears it. (Task 2 test `test_project_max_workers_patch`.)
- Raising `max_reviewers` while reviews are queued starts them at once, without a restart. (Task 2 test `test_raising_max_reviewers_drains_queue`.)
- After a server restart, the review limit comes from the stored setting, not the env var. (Task 2 test `test_review_rule_uses_stored_limit`.)
- A database on schema v7 upgrades to v8 with no data lost and `max_workers` NULL. (Task 1 test `test_migration_v8`.)
- Booleans (`true`) and floats (`2.5`) sent as a limit are rejected, not stored as 1 or 2. (Task 2 test `test_settings_reject_bad_values`.)

---

### Task 1: Store — settings table and `projects.max_workers` (schema v8)

**Files:**
- Modify: `kanban_store/schema.sql` (add `settings` table; header comment `v8`)
- Modify: `kanban_store/store.py` (`Project`, `_migrate`, new `_migrate_v8`, `update_project`, `_row_to_project`, new settings methods)
- Test: `tests/test_store.py` (update `test_migration_v7_adds_auto_merge`: version assertions become `"8"`)

**Interfaces:**
- Produces:
  - `SETTINGS_KEYS: tuple[str, ...] = ("max_workers_total", "max_workers_per_project", "max_reviewers")` in `kanban_store/store.py`.
  - `Store.get_settings() -> dict[str, int]`: all three keys, stored value else default.
  - `Store.update_settings(**values: int) -> dict[str, int]`: upserts the given keys (`KeyError` on an unknown key), returns `get_settings()`. No range check here (the API validates).
  - `Project.max_workers: int | None = None` (so `to_public()` carries it).
  - `Store.update_project(..., max_workers: int | None | object = UNSET)`: `UNSET` (a module-level sentinel, exported) = leave alone, `None` = clear, int = set.

- [ ] **Step 1: Write failing tests** in `tests/test_store.py`:
  - `test_settings_defaults(store, monkeypatch)`: with `KANBAN_REVIEW_MAX_CONCURRENT` unset → `{"max_workers_total": 4, "max_workers_per_project": 2, "max_reviewers": 1}`; with it set to `"3"` → `max_reviewers == 3`.
  - `test_update_settings(store)`: `update_settings(max_workers_total=6)` returns total 6, others default; survives a new `Store(same path)`; `update_settings(bogus=1)` raises `KeyError`.
  - `test_project_max_workers(store)`: default `None`; `update_project("proj", max_workers=3).max_workers == 3`; `update_project("proj", name="X").max_workers == 3`; `update_project("proj", max_workers=None).max_workers is None`.
  - `test_migration_v8(tmp_path)`: build a v7 db (copy the v6 fixture SQL from `test_migration_v7_adds_auto_merge`, add `auto_merge` column, version `'7'`), open `Store` → version `"8"`, `get_project("p").max_workers is None`, `get_settings()["max_workers_total"] == 4`.
- [ ] **Step 2:** `.venv/bin/python -m pytest tests/test_store.py -q` → the new tests fail.
- [ ] **Step 3: Implement.** `settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)` in `schema.sql`; `_migrate_v8` adds `projects.max_workers INTEGER` (nullable, no default) if missing and sets version 8, following `_migrate_v7`'s pattern; called after `_migrate_v7`. The `max_reviewers` default reads the env var at call time.
- [ ] **Step 4:** `.venv/bin/python -m pytest -q` → all pass.
- [ ] **Step 5: Commit** `feat(store): settings table and per-project max_workers (schema v8)`.

---

### Task 2: API — `/api/settings`, project `max_workers`, live review limit

**Files:**
- Modify: `kanban_ui/main.py` (new `SettingsUpdate` model, `GET`/`PATCH /api/settings`, `ProjectUpdate.max_workers`, `update_project`)
- Modify: `kanban_ui/review/__init__.py` (`review_rule`, `submit_review`, new `apply_review_limit`)
- Modify: `kanban_ui/automation/rules.py:681` (`restore` passes `store` to `review_rule`)
- Modify: `docs/INTEGRATION.md` (two rows in the endpoint table; note `max_workers` on projects)
- Test: `tests/test_settings_api.py` (new), `tests/test_review_api.py`

**Interfaces:**
- Consumes: Task 1's `Store.get_settings`, `Store.update_settings`, `UNSET`, `update_project(max_workers=…)`.
- Produces:
  - `GET /api/settings` → `{"max_workers_total": int, "max_workers_per_project": int, "max_reviewers": int}`.
  - `PATCH /api/settings` body: any subset of those keys, each `StrictInt` with `ge=1, le=20`; unknown keys → 422 (`extra="forbid"`). Returns the full settings.
  - `PATCH /api/projects/{id}` accepts `max_workers: StrictInt (1–20) | None`; only applied when the key is in `req.model_fields_set`.
  - `review_rule(store: Store | None = None) -> dict`: `max_concurrent` = `store.get_settings()["max_reviewers"]` when a store is given, else the env/1 default.
  - `apply_review_limit(store: Store) -> None`: sets `rules_mod._commands._limits[REVIEW_KEY]` to the stored value, then `rules_mod._commands.drain(REVIEW_KEY)`. Must run on the event loop (so `PATCH /api/settings` is `async def`).

- [ ] **Step 1: Write failing tests.** In `tests/test_settings_api.py` (module `client` fixture like `tests/test_review_api.py`; reset settings to defaults after each test):
  - `test_get_settings_defaults`: values 4 / 2 / 1.
  - `test_patch_settings`: `{"max_workers_total": 6}` → 200, total 6; a following GET agrees.
  - `test_settings_reject_bad_values`: each of `0`, `21`, `true`, `2.5`, `"3"`, and `{"bogus": 1}` → 422; settings unchanged.
  - `test_project_max_workers_patch`: `{"max_workers": 3}` → project JSON `max_workers == 3`; `{"name": "Renamed"}` keeps 3; `{"max_workers": null}` → `None`; `{"max_workers": 0}` → 422.
  In `tests/test_review_api.py` (reuse the `started` fixture):
  - `test_review_rule_uses_stored_limit`: after `update_settings(max_reviewers=3)`, `review_rule(main._store)["action"]["max_concurrent"] == 3`.
  - `test_raising_max_reviewers_drains_queue`: two cards, max_reviewers 1 → second review queued; `PATCH /api/settings {"max_reviewers": 2}` → both cards `running == ["review"]`, none queued. Reset to 1 afterwards.
  - `test_lowering_max_reviewers_keeps_running`: two running at limit 2; patch to 1 → both still running; a third card's review is queued.
- [ ] **Step 2:** `.venv/bin/python -m pytest tests/test_settings_api.py tests/test_review_api.py -q` → new tests fail.
- [ ] **Step 3: Implement** per the Interfaces block. `submit_review` passes `store` to `review_rule`; `restore` builds `review_rule(store)`.
- [ ] **Step 4:** `.venv/bin/python -m pytest -q` → all pass.
- [ ] **Step 5: Commit** `feat(api): board-wide agent limits and live review limit`.

---

### Task 3: UI — Settings dialog and project max-workers field

**Files:**
- Modify: `kanban_ui/static/index.html` (⚙ button `#btn-settings` in `.topbar__actions` before `#btn-automation`; a `#settings-modal` reusing `.modal` / `.modal__panel--narrow` / `.field`; a `Max workers` field `#p-max-workers` in `#proj-modal` after "Project directory")
- Modify: `kanban_ui/static/app.js` (`openSettings()`, `saveSettings()`, `closeSettings()`; `openEditProj` / `openNewProj` / `saveProj` handle `#p-max-workers`)
- Modify: `kanban_ui/static/styles.css` only if the reused classes don't fit

**Interfaces:**
- Consumes: Task 2's `GET`/`PATCH /api/settings` and project `max_workers`.

Copy: dialog title **Settings**; fields **Workers in total**, **Workers per project (default)**, **Reviews at the same time**; hint under the group: "Lowering a limit doesn't stop running agents; new ones wait until the count drops below it." Project field label **Max workers**, placeholder `default (N)` with N = current `max_workers_per_project`, hint "Empty: use the board default." Inputs are `type="number" min="1" max="20" step="1"`.

- [ ] **Step 1:** Add the markup and handlers. `saveSettings` PATCHes only changed fields, toasts the server's 422 `detail` on error, closes on success. `saveProj` (edit) sends `max_workers: null` for an empty field and the integer otherwise; for a new project it PATCHes after creation only when the field is filled. Escape and backdrop close the dialog like `#proj-modal`.
- [ ] **Step 2:** `node --check kanban_ui/static/app.js` → no output.
- [ ] **Step 3:** Run a throwaway board (`KANBAN_DB=<scratch>/tasks.db KANBAN_RULES_FILE=<scratch>/rules.json KANBAN_INBOX_DIR=<scratch>/inbox KANBAN_WEBHOOKS_FILE=<scratch>/webhooks.json KANBAN_PORT=7790 .venv/bin/python -m kanban_ui`), and check with curl that `GET /api/settings` and `GET /` (the HTML contains `id="settings-modal"` and `id="p-max-workers"`) answer; stop it afterwards.
- [ ] **Step 4: Commit** `feat(ui): settings dialog and per-project max workers`.

---

### Task 4: Autopilot reads its caps from the board (local, `Kanban/` is not in the repo)

**Files:**
- Modify: `Kanban/bin/kanban` (`main`, `projects`, `status`, `claim`)
- Modify: `Kanban/MAIN_AGENT.md:20`, `Kanban/prompts/first-message.md`, `Kanban/README.md` (config row)
- Test: `Kanban/tests/test_kanban_caps.py` (new, `unittest`, like `test_kanban_sync.py`)

**Interfaces:**
- Consumes: `GET /api/settings`, `GET /api/projects` (`max_workers`, `id`, `name`).
- Produces: `caps() -> tuple[int, dict[str, int], int]` in `bin/kanban`: `(total_cap, {slug: cap}, default_cap)`; one board read per CLI call; on any error falls back to `CFG["max_workers_total"]`, `{}`, `CFG["max_workers_per_project"]`. A slug missing from the dict uses `default_cap`.

- [ ] **Step 1: Write failing tests** (load `bin/kanban` with `importlib.machinery.SourceFileLoader`, patch its `get`): board answers → caps from settings, project with `max_workers: 3` → 3 under `slugify(name)`, project with `null` → absent; `get` raising `OSError` → config.json values.
- [ ] **Step 2:** `cd Kanban && python3 -m unittest -q` → new tests fail.
- [ ] **Step 3: Implement `caps()`** and use it everywhere `CFG["max_workers_*"]` is read; `claim` checks `mine >= proj_caps.get(slug, default_cap)`; `projects`/`status` print each project's own cap; `--json` adds `"cap"` per project row.
- [ ] **Step 4:** `cd Kanban && python3 -m unittest -q` → pass; `Kanban/bin/kanban status` against the live board prints caps.
- [ ] **Step 5:** Update the three docs: caps come from the board's ⚙ Settings (fallback `config.json`). No commit (untracked folder).
