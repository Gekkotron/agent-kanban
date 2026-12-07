# Header Cleanup Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Cut the board's top bar from 11 controls to 6 and replace the 🤖 agent count with an activity light.

**Architecture:** Static front end only (`kanban_ui/static/{index.html,app.js,styles.css}`). Removed controls lose their markup and handlers; Snapshot and theme style get rows in the existing Settings modal that act immediately (not on Save). No backend change.

**Tech Stack:** Vanilla JS, CSS, FastAPI static serving. No JS test framework in the repo: checks run in headless Chrome over CDP on a throwaway board (port 7790).

**Spec:** `docs/superpowers/specs/2026-12-07-header-cleanup-design.md`

## Global Constraints

- Bar after the change: live dot, agents pill, ⚙, ⏸, ◐, + Task; `C!` only when the Claude CLI is signed out or missing.
- Shortcuts: `n`, `t`, `p`, `r`, `/`, `\` keep working; `d` does nothing.
- Agents pill copy: `N running` (N ≥ 1), `idle` (0), `N needs you` (needs_me ≥ 1, takes precedence).
- Pill dot colours: running = `--trace-color` of the current theme; idle = `--muted`; needs you = existing amber `#d97706`.
- `prefers-reduced-motion: reduce` → no pulse.
- Never touch the live board on 7777 for checks.

## Review Focus

1. A browser whose localStorage has `kb.density = "compact"` → board renders at normal density (the class is never applied).
2. Claude auth check fails (network error) → `C!` shows, so a broken review setup is never hidden.
3. Settings opened, theme style changed, then Cancel → the new style stays (it applies immediately, like `p`).
4. `needs_me` > 0 while workers run → the pill says `needs you`, amber, not `running`.
5. Narrow window (≤ 720 px) → the bar does not wrap or overflow (same check as T-310's narrow-width fix).

---

### Task 1: Remove density, refresh button, and fold Snapshot + theme style into Settings; hide C when OK

**Files:**
- Modify: `kanban_ui/static/index.html` (topbar actions; settings modal body)
- Modify: `kanban_ui/static/app.js` (LS.DENSITY, state.density, render density toggle, `toggleDensity`, `d` key, button wiring, `refreshClaudeAuth`, `openSettings`)
- Modify: `kanban_ui/static/styles.css` (`.board.is-compact` rules, `.claude-auth--ok` hidden)
- Modify: `README.md:30`, `docs/USECASES.md:124,213` (density mentions)

**Interfaces:**
- Produces: `#s-profile` (`<select>` with PROFILES values, labels from PROFILE_LABELS) and `#btn-settings-snapshot` in the Settings modal; `setProfile(name: string)` used by both `toggleProfile()` and the select.

- [ ] **Step 1:** Delete `#btn-density`, `#btn-profile`, `#btn-refresh`, `#btn-snapshot` from the topbar; delete `toggleDensity`, the `d` key branch, the density lines in render and state, `LS.DENSITY`, and the `.board.is-compact` CSS.
- [ ] **Step 2:** Add an "Appearance" field (theme style select `#s-profile`) and a "Board" field (`Snapshot board` button `#btn-settings-snapshot`, hint "Saves the board to snapshots/") at the top of the Settings body. The select calls `setProfile` on change; the button calls `snapshot()`. `openSettings` sets the select from `data-profile`.
- [ ] **Step 3:** In `refreshClaudeAuth`, the `--ok` state hides the button (`btn.hidden = true`), every other state shows it; its mark reads `C!`.
- [ ] **Step 4:** Update README/USECASES lines to drop density.
- [ ] **Step 5:** Run `.venv/bin/python -m pytest -q`; expected: all pass (no backend change).
- [ ] **Step 6:** Commit `feat(ui): slim the top bar; theme style and Snapshot move to Settings (T-324)`.

### Task 2: Agents activity pill

**Files:**
- Modify: `kanban_ui/static/app.js` (`renderAgentsButton`)
- Modify: `kanban_ui/static/index.html` (`#btn-agents` initial content)
- Modify: `kanban_ui/static/styles.css` (`.agents-btn`)

**Interfaces:**
- Consumes: `data.counts.{workers,jobs_running,needs_me}`, `data.main` as today.
- Produces: `#btn-agents` with `.agents-btn__dot` + `.agents-btn__label`, and a `data-state` of `running | idle | needs`.

- [ ] **Step 1:** `renderAgentsButton` sets `data-state` (needs > running > idle) and the label copy from Global Constraints; aria-label stays `Running agents: N` (plus `, N need you`).
- [ ] **Step 2:** CSS: 8 px round dot; `running` uses `--trace-color` with a 1.6 s opacity/scale pulse; `idle` hollow grey; `needs` amber fill, button styling as today's `.is-needs-me`; reduced motion disables the pulse. `--trace-color` must be readable on the bar in both themes (define it on `:root` if it is currently scoped to `.card`).
- [ ] **Step 3:** Commit `feat(ui): agents button as an activity light (T-324)`.

### Task 3: Browser verification

- [ ] **Step 1:** Start a throwaway board on 7790 (scratch DB, empty rules) and headless Chrome; evaluate:
  - topbar `.topbar__actions` visible buttons are exactly `[btn-agents, btn-settings, btn-automation, btn-theme, btn-new]` (+ `btn-claude-auth` only when not signed in);
  - with `localStorage["kb.density"]="compact"` reloaded, `#board` lacks `is-compact`;
  - pressing `d` changes nothing; `p` changes `data-profile`;
  - Settings shows `#s-profile` and `#btn-settings-snapshot`; changing the select sets `data-profile` before Save;
  - `renderAgentsButton({counts:{workers:2,jobs_running:1,needs_me:0}})` → label `3 running`, `data-state=running`; `{workers:0,...}` → `idle`; `needs_me:1` → `1 needs you`, `data-state=needs`;
  - at 700 px width the topbar's `scrollWidth <= clientWidth`.
- [ ] **Step 2:** Screenshots light + dark of the bar for the PR; stop server and Chrome.
