# Working-card animation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Cards with work running on them get a light that travels around their border. Cards whose "working" report has gone stale get a still amber ring.

**Architecture:** A pure `cardWorkState(t)` in `app.js` decides `"working"`, `"stale"` or `null`. `cardEl()` maps that to the `.is-working` / `.is-work-stale` classes, and gives working cards a negative animation delay so the light keeps its phase across re-renders. `styles.css` draws the ring on `.card::before`, masked to a 2px band, with a `conic-gradient` turned by an animated `@property` angle.

**Tech Stack:** vanilla JS (classic script, global functions), plain CSS. No build step and no JS test runner in the repo.

**Spec:** `docs/superpowers/specs/2026-12-07-working-card-animation-design.md`

## Global Constraints

- Light colours: transparent for most of the loop, then `#A9C6FA`, then `#2F6FE0`. Ring 2px. One lap 2.6s (`2600ms`), linear, infinite. No glow.
- Stale ring: still, full, `#d97706`, opacity about 0.7, 2px.
- Reduced motion: the working ring is still, `#2F6FE0`, opacity about 0.6. The stale ring doesn't change.
- Nothing changes card size or layout. The ring has `pointer-events: none`.
- The theme backgrounds and the red `.is-prio-high` stripe stay visible. The ring is transparent except for the light.
- Commits are authored as Gekkotron (`-c user.name=Gekkotron -c user.email=60887050+Gekkotron@users.noreply.github.com`). No `/Users/...` paths in committed files.
- UI checks use a throwaway board on port 7790 driven by headless Chrome over CDP. Scripts stay in the session scratchpad. Never use the live board on 7777.

## Review Focus

1. **A HIGH/CRIT card that is working.** Its left border is 3px, not 1px. The ring must sit flush on the outer edge and not leave a gap inside the red stripe (Task 2, step 3 checks it).
2. **The board reloads while a card is working.** The light must not snap back to the top-left. Two cards rendered at different times must show the light at the same point of the lap (Task 1, assertion on `--trace-delay`).
3. **A card with both a stale agent and a running job or worker.** It must show the moving light, not amber (Task 1 fixture `jobAndStale`).
4. **A report goes stale with no event arriving.** The card turns amber on the next reload: the 60s live-safety reload, or the 10s offline poll. No new timer is added. Note this in the PR.
5. **Cyberpunk and Horizon cards** (clip-path corners, gradient backgrounds). The light shows and the card background is unchanged (Task 2 screenshots).

---

### Task 1: Decide and mark working / stale cards

**Files:**
- Modify: `kanban_ui/static/app.js`. Add `cardWorkState` and `TRACE_MS` next to `agentStale` (about line 345). Use them in `cardEl` (about lines 371-376).
- Test: `<scratchpad>/t316_cdp_check.py` (not committed).

**Interfaces:**
- Produces: `const TRACE_MS = 2600;` and `function cardWorkState(t) -> "working" | "stale" | null`. The card element gets the class `is-working` or `is-work-stale`. A working card also gets the inline custom property `--trace-delay: -<Date.now() % TRACE_MS>ms`.

- [ ] **Step 1: Write the CDP check.** Start a throwaway board on 7790 (see memory `browser-checks-headless-chrome`), open `/p/<project>` in headless Chrome, and `Runtime.evaluate` the following. Let `old = new Date(Date.now() - 10*60*1000).toISOString()` and `now = new Date().toISOString()`. Base fixture: `{id:"T-1", title:"x", size:"S", status:"in_progress"}`.
  - `cardWorkState(base) === null`
  - `cardWorkState({...base, running:["agent"]}) === "working"`
  - `cardWorkState({...base, running:["review"], status:"testing"}) === "working"`
  - `cardWorkState({...base, worker:{started: now}}) === "working"`
  - `cardWorkState({...base, agent:{state:"working", updated_at: now}}) === "working"`
  - `cardWorkState({...base, agent:{state:"working", updated_at: old}}) === "stale"`
  - `jobAndStale`: `cardWorkState({...base, running:["agent"], agent:{state:"working", updated_at: old}}) === "working"`
  - `cardWorkState({...base, agent:{state:"question", updated_at: now}}) === null`, and the same for `"idle"`
  - `cardEl({...base, running:["agent"]}).classList.contains("is-working")` is true, and `is-work-stale` is false
  - `cardEl(<stale fixture>).classList.contains("is-work-stale")` is true, and it has no `--trace-delay`
  - Phase: build two working cards 700ms apart. Each `-parseFloat(el.style.getPropertyValue("--trace-delay"))` is in `[0, 2600)`, and `(delay2 - delay1)` mod 2600 is within 100 of 700. This means they share one clock.

- [ ] **Step 2: Run it before the change.** Expected: FAIL with `cardWorkState is not defined`.

- [ ] **Step 3: Implement.** In `cardWorkState`: a non-empty `t.running` or `t.worker?.started` returns `"working"` first. Otherwise `t.agent?.state === "working"` returns `agentStale(t.agent) ? "stale" : "working"`. Otherwise it returns `null`. In `cardEl`, add the class, and for `"working"` set `--trace-delay`. Put a comment by `TRACE_MS` saying it must match `--trace-duration` in `styles.css`.

- [ ] **Step 4: Run the checks.** `node --check kanban_ui/static/app.js` must give no output. The CDP check must pass every assertion. `.venv/bin/python -m pytest -q` must still be green.

- [ ] **Step 5: Commit.** `feat(ui): mark cards with running work (T-316)`

### Task 2: Draw the ring, then ship

**Files:**
- Modify: `kanban_ui/static/styles.css`. Add the new block after the `kb-pulse` keyframes (about line 1471). Extend the existing `@media (prefers-reduced-motion: reduce)` block (about line 1963).
- Test: `<scratchpad>/t316_shots.py` (not committed), screenshots in the scratchpad.

**Interfaces:**
- Consumes: the `.is-working` / `.is-work-stale` classes and `--trace-delay` from Task 1.
- Produces: `@property --trace-angle { syntax:'<angle>'; initial-value:0deg; inherits:false }`, `@keyframes card-trace`, and the custom properties `--trace-duration: 2600ms`, `--trace-color: #2F6FE0`, `--trace-tail: #A9C6FA`, `--stale-color: #d97706` on `.card`, so themes can override them later.

- [ ] **Step 1: Add the CSS.**
  - `.card.is-working::before, .card.is-work-stale::before`: `content:""`, `position:absolute`, `inset:-1px`, `border-radius:inherit`, `padding:2px`, `pointer-events:none`. Mask it to the padding band with `mask: linear-gradient(#000 0 0) content-box exclude, linear-gradient(#000 0 0)` plus the `-webkit-mask` / `-webkit-mask-composite: xor` pair.
  - `.card.is-prio-high::before`: `left:-3px` so it covers the 3px stripe edge.
  - Working: `conic-gradient(from var(--trace-angle), transparent 0 55%, var(--trace-tail) 72%, var(--trace-color) 88%, transparent 100%)` with `animation: card-trace var(--trace-duration) linear infinite` and `animation-delay: var(--trace-delay, 0ms)`.
  - Stale: `background: var(--stale-color); opacity: .7`, with no animation.
  - Reduced motion: the working ring gets `animation:none; background:var(--trace-color); opacity:.6`.

- [ ] **Step 2: Screenshot every state.** On the 7790 board, inject fixture cards into a column with `cardEl` (one of each: working, working HIGH, stale, idle, question). Take screenshots in the `standard`, `cyberpunk` and `horizon` profiles, and once with `Emulation.setEmulatedMedia` `prefers-reduced-motion: reduce`.

- [ ] **Step 3: Check the screenshots by eye.**
  - Working cards show a blue arc on the border, and idle and question cards show none.
  - The HIGH card shows its red stripe with the ring flush on the outer edge.
  - The stale card has a full amber ring.
  - The card backgrounds in Cyberpunk and Horizon are unchanged.
  - With reduced motion, the working ring is a full, faint blue ring.
  - Also confirm with `getAnimations()` that the working card's `::before` animation is running.

- [ ] **Step 4: Run the regression checks.** Re-run the Task 1 CDP check and `pytest -q`. Both must pass.

- [ ] **Step 5: Commit.** `feat(ui): tracing light on working cards, amber ring when stale (T-316)`

- [ ] **Step 6: Push and open the PR.**
  - Push `feat/working-card-animation` and open the PR with `--repo Gekkotron/agent-kanban`, base `feat/agents-panel` (stacked on #11), using `GH_TOKEN=$(gh auth token -u Gekkotron)`.
  - The PR body attaches no screenshots containing local paths, and it notes Review Focus item 4.
  - Watch CI until it's green.
  - Move T-316 to `testing` with a comment that links the PR.
