# Agent limits on the board — design

## Why

Worker caps live in `Kanban/config.json` (4 in total, 2 per project, same for every project) and the
number of reviews running at once in the `KANBAN_REVIEW_MAX_CONCURRENT` env var (1). Changing any of
them means editing a file or restarting the server. The user wants to set them from the board, and
to give a project its own worker cap.

## Goals

- Three board-wide limits, editable in the UI: **workers in total**, **workers per project**
  (the default), **reviews at the same time**.
- An optional **max workers** per project, overriding the default.
- A new review limit applies at once: raising it starts queued reviews, no restart.
- The autopilot (`Kanban/bin/kanban claim`) enforces the worker caps read from the board.

## Non-goals

- A per-project review limit (the review limit is one board-wide number).
- The board launching or stopping workers itself. It stores the caps; the autopilot enforces them.
- Cancelling anything when a limit is lowered (confirmed by the user): running workers and reviews
  keep going to the end; the lower limit only holds back new ones until the count drops below it.

## Approaches

- **A. Limits stored in the board, edited in its UI** — chosen. One source of truth next to the
  existing per-project Auto-merge setting; the review limit can be applied live.
- B. The board UI edits `Kanban/config.json`. Couples the server to a folder outside this repo,
  and the review limit would still need a restart.
- C. Files only (`config.json` per-project map, env var). Cheapest, but no UI: what the user wants
  to get away from.

## Design

**Storage (schema v8).** A `settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)` table and a
nullable `projects.max_workers INTEGER` column. Keys and defaults: `max_workers_total` 4,
`max_workers_per_project` 2, `max_reviewers` (the env var if set, else 1, used only while no value is
stored). Every value is an integer from 1 to 20 (my call: a sane upper bound, 0 would silently
stop everything).

**API.**
- `GET /api/settings` → `{max_workers_total, max_workers_per_project, max_reviewers}`.
- `PATCH /api/settings` with any of these; 422 outside 1–20.
- `PATCH /api/projects/{id}` accepts `max_workers` (an integer, or `null` to go back to the default);
  projects carry `max_workers` in their JSON.
- Changing `max_reviewers` updates the review job's limit in the command runner and drains its
  queue, so newly free slots start waiting reviews right away.

**UI.**
- A ⚙ button in the top bar opens a **Settings** dialog with the three numbers.
- The project dialog (edit) gets a **Max workers** number field, placeholder "default (2)"; empty
  means default.

**Autopilot (`Kanban/`, outside this repo; edited locally).** `bin/kanban` reads `/api/settings`
and each project's `max_workers` (matched by board id) and falls back to `config.json` when the
board doesn't answer. `kanban projects` / `status` show each project's own cap. `MAIN_AGENT.md`
and `prompts/first-message.md` say the caps come from the board instead of "2 / 4".

## Left to the builder

Dialog styling (reuse the existing modal and field classes), test layout, and how `kanban` caches
the board's answer within one call.
