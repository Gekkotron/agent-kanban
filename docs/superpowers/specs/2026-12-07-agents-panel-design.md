# Agents panel (card T-314) — design

## Why

"I don't see which agents are working." Workers launched by `kanban-main` are spread over several
projects; the board shows one project at a time, a worker's start time is never shown, the board's own
review/command jobs only appear as a chip on one card, and `kanban-main` itself is only visible in
⚙ Settings. The user wants one place that lists every running agent, and the same facts on the card and
its board preview.

## Goals / non-goals / anti-goals

- One **Agents** panel listing `kanban-main`, every running worker (all projects), and the board's
  running and queued jobs; it updates live (T-315's `/ws`).
- The card's Worker section and the board card show how long the worker has been running.
- Non-goal: controlling agents from the panel (stop, message, restart). Read-only.
- Anti-goal: the panel must never make `se` / `gh` calls or slow the board; it only reads what the sync,
  the tick and the command runner already know.

## Approaches

- **A. One `GET /api/agents` endpoint aggregating existing data** — chosen by the user.
- B. Build the panel client-side from `/api/board` per project: N requests, no branch or start time.
- C. Query `se` live from the endpoint: slow, duplicates the 60 s sync.

## Design

**`GET /api/agents`** (read-only; fine to expose on the MCP bridge) returns:

- `main`: `{label, enabled, state, state_at, tick: {last_at, last_result, last_error}}`. `state` is the
  `kanban-main` agent state the last tick saw (`idle`, `working`, `missing`, …, or `null` before the first
  tick); the autopilot runner keeps it in memory next to its tick status.
- `workers`: one entry per slot with `state == "running"` in `kanban_data/*-main-agent-state.json`
  (project = the file's slug, skipping projects the board doesn't know): `{project_id, project_name,
  task_id, title, label, branch, worktree (basename only), started, agent}` where `agent` is the card's
  `task_agent_status` row (state, detail, pr_number, pr_url, ci, updated_at) or `null`. Sorted: question /
  approval first, then by `started`.
- `jobs`: the command runner's running jobs (`started_at`) then queued jobs (`position`), each with
  `{project_id, task_id, title, rule, status: "running"|"queued", started_at|position}`.
- `counts`: `{workers, jobs_running, jobs_queued, needs_me}` for the top-bar button.

**Top bar:** a 🤖 button with the number of running agents (workers + running jobs, plus 1 when
`kanban-main` is working). It turns amber when a worker waits on the human. Clicking opens a right-side
panel (same dialog styling as Settings) with three sections, in this order: `kanban-main`, Workers, Board jobs. A row shows
project, card id and title, state icon, elapsed time ("42 min", "1 h 05"), PR and CI chip, and the question's first line.
Clicking a row closes the panel and opens the card, switching project if needed.

**Live:** while the panel is open it reloads `/api/agents` on `agent`, `jobs`, `autopilot` and `task`
messages (debounced like the board); the button's count reloads on the same messages. Elapsed times
tick once a minute client-side.

**Card:** the Worker section gains "Started <time> (42 min ago)" and "Branch <name>" when the card has a
running slot; `/api/board` and `GET /api/tasks/{id}` add `worker: {started, branch}` from the slot file.
The board card shows a small elapsed chip ("42m") next to the agent chip while the worker runs.

## Left to the builder

How slot files are read and cached per request, panel markup and CSS (reuse the Settings dialog's
classes), the exact elapsed-time format helper, test layout.
