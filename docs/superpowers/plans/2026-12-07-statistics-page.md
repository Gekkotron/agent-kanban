# Statistics page Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A Statistics dialog showing cards finished, workers started, agent hours, PRs opened and PRs merged for Today / 7 d / 30 d / All, across all projects or one project.

**Architecture:** One pure module `kanban_ui/stats.py` turns store rows and slot-file entries into the response; `GET /api/stats` wires it; `app.js` renders a dialog. Slot release stamps `ended`.

**Tech Stack:** Python 3.12 (FastAPI, sqlite3, zoneinfo), vanilla JS/CSS, pytest.

**Spec:** `docs/superpowers/specs/2026-12-07-statistics-page-design.md`

## Global Constraints

- Never call `gh` or `se` from the stats path; read only the store and slot files.
- Metric keys, in display order: `cards_done`, `workers_started`, `agent_hours`, `prs_opened`, `prs_merged`.
- Period keys: `today`, `7d`, `30d`, `all`. `today` starts at local midnight in `tz`; unknown `tz` → UTC.
- Every metric value is `{"value", "exact", "note"}`; `agent_hours` rounded to 0.1.
- No new colours: reuse existing CSS variables.

## Review Focus

- A slot entry with a missing or unparsable `started` → skipped, no 500.
- A card moved to Done twice in a period → counted once.
- A worker still running → its hours run up to now, counted as exact.
- An unknown `project` id → 404; an unknown `tz` → UTC, no error.
- A slot file of a project whose card ids belong to another project (slug collision) → those entries skipped.

---

### Task 1: Slots stamp `ended` on release

**Files:** Modify `kanban_ui/autopilot/slots.py` (`main` release branch, `release_finished`). Test: `tests/autopilot/` slot tests.

- [ ] Test: after `release_finished`, the entry has `ended` matching `^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$`; same for the `release` command.
- [ ] Run, see it fail; implement with one helper `_utc_now()` used by claim and both releases; run, pass; commit.

### Task 2: Store query + `kanban_ui/stats.py`

**Files:** Modify `kanban_store/store.py` (add `stats_rows(project_id: str | None) -> dict`). Create `kanban_ui/stats.py`. Test: `tests/test_stats.py`.

**Interfaces:**
- `Store.stats_rows(project_id)` → `{"moves": [(task_id, project_id, ts, to_status)], "merged": [(task_id, project_id, ts)], "pr_cards": {task_id}, "moved_at": {task_id: ts}}` — moves are `action='move'` rows; merged are comment rows starting `✅ merged #`.
- `stats.compute(rows, slot_entries, projects, *, now: datetime, tz: ZoneInfo, project_id: str | None) -> dict` — the spec's response body (minus `generated_at` formatting done here too).
- `slot_entries`: list of `(project_id, task_id, entry_dict)` already matched to projects.

Tests (each with fixed `now`, tz `Europe/Paris` where the edge matters):
- [ ] `cards_done` counts distinct cards, exact; a move at 23:30 UTC the day before counts as Today in Paris when local midnight is earlier.
- [ ] `workers_started` counts entries by `started`; entry with bad `started` skipped.
- [ ] `agent_hours`: `ended` → exact; running → up to now, exact; released without `ended` → card's next finishing move after `started`, `exact` false; overlap clipped to the period.
- [ ] `prs_opened` = pr cards with first move to testing in period, `exact` false.
- [ ] `prs_merged`: review comment only → exact; pr card moved to done with no comment → counted, `exact` false.
- [ ] `projects` breakdown present without filter, empty with one; `daily` has 30 entries oldest first.
- [ ] Implement, run, pass, commit.

### Task 3: `GET /api/stats`

**Files:** Modify `kanban_ui/main.py`; `kanban_ui/agents.py` (expose a helper reading all slot entries matched to projects, reusing `_project_slots` logic without the running filter); `docs/openapi.yaml` (`make openapi`). Test: `tests/test_stats.py` (API part).

- [ ] Tests: 200 with all four periods and five metrics; `project=nope` → 404; `tz=Not/AZone` → `"tz": "UTC"`; slot file entries are counted.
- [ ] Implement, run, pass, regenerate openapi, commit.

### Task 4: Statistics dialog

**Files:** `kanban_ui/static/index.html` (📊 button `#btn-stats`, `#stats-modal`), `kanban_ui/static/app.js`, `kanban_ui/static/styles.css`. Test: `tests/test_dialogs_markup.py`.

- [ ] Markup test: `#btn-stats` and `#stats-modal` exist; the modal has a close button.
- [ ] Implement: period tabs, project select, 5 tiles (`~` + title note on estimates), SVG bar chart for the selected tile over `daily`, project table (row click filters), reload debounced 1 s on `task`/`agent` live messages while open, Esc / × closes.
- [ ] Headless Chrome check on a :7790 throwaway board; commit.

### Task 5: Verify and ship

- [ ] `uv run pytest -q` green; README feature list mentions the Statistics dialog; CHANGELOG entry; PR.
