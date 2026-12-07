# Statistics page (card T-335): design

## Why

"How many agents ran, for how long, how many PRs were opened and merged, how many issues were fixed:
today, this week, this month." The board already keeps most of these facts (card moves, PR links,
worker slots, the review runner's comments), but nothing adds them up. The user wants one page with
the totals for every project, and the option to look at one project.

## Goals / non-goals / anti-goals

- A **Statistics** dialog, opened from a 📊 button in the top bar, with these metrics:
  workers started, agent hours, PRs opened, PRs merged, and cards finished (moved to Done).
- Periods: **Today** (since local midnight), **Last 7 days**, **Last 30 days** (rolling, up to now)
  and **All time**. Today is in the browser's time zone.
- Scope: all projects by default, with a project filter. A per-project table appears under the
  totals when no filter is set.
- Each number says whether it is **exact** or an **estimate**, with a one-line reason.
- A per-day chart of the last 30 days for the metric that's selected.
- New tracking, approved by the user: a worker slot records `ended` when it is released, so agent
  hours become exact from now on.
- Non-goal: per-person stats, cost/token usage, CSV export.
- Anti-goal: the page must never call `gh` or `se`, or slow the board. It only reads the store and the
  slot files.

## Approaches

- **A. One read-only `GET /api/stats` endpoint that computes everything server-side** (chosen). It
  follows `/api/agents`: one request, the slot files are read on the server (the browser can't read
  them), and the rules for exact vs estimate live in one tested Python module.
- B. Compute in the browser from `/api/board` and card histories: one request per project and per
  card, and no access to slot files. Ruled out.
- C. A new events table that every write feeds: exact for everything, but only from today on, and
  it touches every write path. Ruled out: too big for what the existing data already gives.

## Data and definitions

Every timestamp is UTC in storage. A period is `[start, now)`; `start` is local midnight (Today),
`now - 7 d`, `now - 30 d`, or none (All time).

| Metric | Source | Exact? |
|---|---|---|
| **Cards finished** | distinct cards with a `move` to `done` whose time is in the period | exact |
| **Workers started** | slot entries (`kanban_data/*-main-agent-state.json`) whose `started` is in the period | exact (slots exist since 2026-12-07; earlier workers aren't counted) |
| **Agent hours** | for each slot entry, the overlap of `[started, end]` with the period. `end` = `ended` if set; now if still running; otherwise the card's first move to testing/uat/done/blocked/cancelled after `started` (estimate), else its `moved_at` (estimate) | exact only when no entry needed an estimate |
| **PRs opened** | cards with a `pr` link, dated by the card's first move to `testing` (links have no timestamp) | estimate |
| **PRs merged** | the review runner's `✅ merged #N` comment (exact); plus cards with a `pr` link moved to `done` in the period with no such comment (estimate: merged by hand, or the PR may have been closed) | exact when every merge came from the review runner |

Slot entries are matched to projects the way `/api/agents` does: the file's slug is the project's
slugified name, and the card must exist in that project. Entries for unknown cards are skipped.
Archived cards count; deleted cards are gone with their history.

## API

`GET /api/stats?project=<id>&tz=<IANA name>`. `project` is optional (all projects). `tz` defaults to
UTC and falls back to UTC when it's unknown.

```json
{
  "generated_at": "…",
  "tz": "Europe/Paris",
  "project": null,
  "periods": ["today", "7d", "30d", "all"],
  "metrics": [{"key": "cards_done", "label": "Cards finished", "unit": "count"}, …],
  "totals": {"today": {"cards_done": {"value": 3, "exact": true, "note": "…"}, …}, …},
  "projects": [{"id": "agentkanban", "name": "agent-kanban", "totals": { same shape as totals }}],
  "daily": [{"date": "2026-11-08", "cards_done": 0, "workers_started": 1, …}],
  "running": 2
}
```

`agent_hours` values are hours rounded to 0.1. `projects` is empty when `project` is set. `daily`
covers the last 30 local days, oldest first, for the same scope.

## Page

```
┌ Statistics ───────────────────────── [All projects ▾] ×┐
│ [Today] [7 days] [30 days] [All time]                  │
│ ┌──────────┐┌──────────┐┌──────────┐┌──────────┐┌─────┐│
│ │ 12       ││ 4        ││ 9.5 h ~  ││ 6        ││ 5 ~ ││
│ │ Finished ││ Workers  ││ Agent h  ││ PRs open ││ Mrgd││
│ └──────────┘└──────────┘└──────────┘└──────────┘└─────┘│
│ ▁▃▅▂▇▁▁▃ last 30 days: <selected tile's metric>          │
│ Project      Finished Workers Hours PRs open PRs merged │
│ agent-kanban  9        3      7.0   5        4          │
└────────────────────────────────────────────────────────┘
```

- `~` marks an estimate; hovering it (title) shows the note.
- Clicking a tile selects the chart metric. Clicking a project row filters to that project.
- While the dialog is open it reloads (debounced) on `task` and `agent` live messages.
- The dialog reuses the Settings and Agents dialog classes and the existing colour variables (no
  new colours; T-332 restyles them).

## Tracking change

`kanban slots release` and the sync's `release_finished` stamp `ended` (UTC, `…Z`) on the entry. Old
entries have no `ended`, and the estimate covers them.

## Left to the builder

Module layout (`kanban_ui/stats.py`, pure functions plus one store query helper), chart markup (a
small inline SVG bar chart), the CSS, the debounce delay, test layout.
