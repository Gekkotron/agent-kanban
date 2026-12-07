# Autopilot inside the board — design

## Why

The autopilot (the `kanban-main` agent that turns Approved cards into worker worktrees) lives in a
separate folder, `agent-kanban/Kanban/`, with its own git repo, its own super.engineering project and
two launchd jobs of its own (an hourly tick and a 60 s sync). The user wants **one project**: starting
the board runs everything, and the `Kanban` project can be removed from super.engineering.

## What exists today (`Kanban/`, to be retired)

| Piece | What it does |
| --- | --- |
| `bin/kanban-tick.sh` (launchd, hourly + at login) | Lock; wait up to 10 min for the board and `se`; `kanban projects --json` → skip when no Approved card and no running worker (unless `FORCE=1`); find the `kanban-main` agent with `se agents list --worktree <Kanban>`: missing → `se layout run tabs --worktree <Kanban> --standalone --provider claude --label kanban-main --prefill --prompt <first-message.md>` and a macOS notification ("press Enter"); `idle` → `se agent send … --prompt <tick-message.md>`; any other state → skip. Logs to `~/Library/Logs/agent-kanban/kanban-tick.log`. |
| `bin/kanban-sync` + `kanban_sync.py` (launchd, every 60 s) | For every running entry of `kanban_data/*-main-agent-state.json` with a worktree: worker state from `se`, PR and CI from `gh`, pushed to the card (`PUT /api/tasks/{id}/agent-status`); a worker's `QUESTION FOR HUMAN:` line becomes a card comment, and the next human comment is relayed back to the worker. Memo in `kanban_data/sync-state.json`. Pure decision core + I/O adapters (`Board`, `Se`, `Gh`), unit-tested. |
| `bin/kanban` | The slot tool `kanban-main` runs: `projects`, `status`, `claim`, `set`, `release`, `drop`; caps from the board (`/api/settings`), state files in `kanban_data/`, one file lock. |
| `MAIN_AGENT.md`, `prompts/first-message.md`, `prompts/tick-message.md` | `kanban-main`'s brief, its first message (the human's authorization) and the hourly message. All quote `Kanban/` paths. |
| `config.json` | board URL, `state_dir` (already `agent-kanban/kanban_data`), `agent_label` `kanban-main`, `exclude_projects` (empty), fallback caps. |

## Goals

- Starting the board (`python -m kanban_ui`, or its launchd job `com.agent-kanban.app`) runs the tick
  and the sync. No other job or folder is needed.
- `kanban-main` lives in the `agent-kanban` super.engineering project (repo root), which is already
  registered.
- An **Autopilot** switch in ⚙ Settings, **off by default**, with the last tick, the last sync and the
  last error visible, and a **Tick now** button.
- Same behavior as today for `kanban-main` and its workers: same tick decisions, same sync behavior,
  same slot tool commands and exit codes, same state files.
- One-time cutover from the old setup without losing in-flight workers.

## Non-goals

- Changing what `kanban-main` does in a tick (its brief) beyond its paths.
- Replacing super.engineering tabs with agents the board spawns itself.
- Importing `Kanban/`'s git history (the files are copied; the old repo stays where it is until the
  user deletes it).

## Anti-goals

- The board must behave exactly as before when the switch is off, for anyone without super.engineering
  or `gh` (this repo is a fork of a public project).
- A slow or failing `se` / `gh` call must never freeze the UI or the API.

## Approaches

- **A. Tick and sync as background loops inside the board server** — chosen by the user. One process,
  one launchd job, an on/off switch and status on the board.
- B. A launcher script running the board plus two shell loops. Easiest to move, but three processes,
  no status, a dead loop goes unnoticed.
- C. Move the files into the repo and keep three launchd jobs. Least work, but not "one thing to run".

## Design

### Code layout

A new package `kanban_ui/autopilot/`:

- `sync.py` — `kanban_sync.py` moved as is (pure core + `Board`/`Se`/`Gh` adapters + `run_once`),
  with paths and the `gh` user taken from config instead of constants.
- `tick.py` — the tick script ported to Python, same decisions as the table above, as a function that
  returns what it did (`"skip: nothing to do"`, `"opened kanban-main"`, `"tick sent"`, `"skip: kanban-main is working"`, …).
  One change from the script: it opens the tab without `--prefill`, so the first message is submitted
  and `kanban-main` starts with no keypress. A held prompt (`prompt_pending` on send) still gets a
  "press Enter" notification.
- `slots.py` — the `kanban` slot tool; `python -m kanban_ui.autopilot` runs its CLI with the same
  commands, output and exit codes. A small `scripts/kanban` wrapper calls it with the repo's venv, so the
  brief can keep saying "`kanban` means `<repo>/scripts/kanban`".
- `runner.py` — the two loops and their status (below).
- `brief/MAIN_AGENT.md`, `brief/first-message.md`, `brief/tick-message.md` — moved, with every
  `Kanban/` path rewritten to the repo (`scripts/kanban`, `kanban_ui/autopilot/brief/MAIN_AGENT.md`,
  the repo root as `kanban-main`'s home).

`Kanban/tests/test_kanban_sync.py` and `test_kanban_caps.py` move to `tests/autopilot/` and run with
the rest of the suite.

### Running inside the server

`lifespan` starts one more task, `AutopilotRunner.run()`:

- **Sync** every 60 s, **tick** at startup (after the board is serving, so its own API answers) and
  every 3600 s. A tick or sync never overlaps itself; the sync and the tick may run at the same time,
  as they do today.
- Both do nothing while `autopilot_enabled` is off. Turning it on runs a tick right away.
- The tick is also skipped while board automation is paused (the ⏸ button already means "no agent
  launches"). The sync keeps running when paused: it only reports status and relays the human's
  answers.
- Every `se`, `gh` and `osascript` call runs off the event loop (`asyncio.to_thread`), with the
  timeouts the scripts already use.
- The sync's `Board` adapter keeps calling the board's own HTTP API (`http://<KANBAN_HOST>:<KANBAN_PORT>`,
  the URL the review job already uses), so its writes go through the same validation and side
  effects as today (`PUT agent-status` triggers the auto-merge review).
- The old 10-minute wait for the board disappears (the board is the one running it); "`se` not
  reachable" stays a skip, recorded as the last error.

### Environment (my calls, from the builder check)

- `kanban-main`'s home is the repo root derived from the package location (`Path(__file__)`), with an
  env override `KANBAN_AUTOPILOT_ROOT` for a board started from a checkout super.engineering doesn't
  know. A wrong home would make every tick see "missing" and open a new tab each hour.
- Every autopilot subprocess (`se`, `gh`, `git`, `osascript`) gets the PATH the old scripts exported
  (`<se bin dir>:/opt/homebrew/bin:/usr/bin:/bin`), and `se` is called by absolute path. The board
  is started by hand today (`uv run python -m kanban_ui`; its launchd job isn't installed), but under
  launchd it would inherit a bare PATH.
- `scripts/kanban` finds the repo's `.venv/bin/python` relative to itself, so `kanban-main` can run it
  from any directory.

### Settings and status

- New setting `autopilot_enabled` (boolean, default false) in the existing `settings` table, through
  `GET/PATCH /api/settings` (which stays human-only on the MCP bridge).
- Other `config.json` values become constants or env vars with today's values as defaults:
  `kanban-main` label, `exclude_projects` (env `KANBAN_AUTOPILOT_EXCLUDE`, comma-separated, empty by
  default), `se` binary (`KANBAN_SE_BIN`, default `~/.super.engineering/bin/se`), `gh` user (the
  existing `KANBAN_GH_USER`, default Gekkotron). State stays in `kanban_data/`.
- `GET /api/autopilot/status` → `{enabled, tick: {last_at, last_result, last_error}, sync: {last_at,
  last_result, last_error}}`; `POST /api/autopilot/tick` runs a tick now (409 when one is running or
  the switch is off). Both human-only on the MCP bridge.
- ⚙ Settings gets an **Autopilot** section: the switch, "Last tick: <time> — <result>", "Last sync:
  <time> — <n> card(s)", the last error in red when there is one, and **Tick now**.
- Ticks and syncs log to the server log (`kanban.autopilot` logger) instead of the two log files.

### Cutover (one time, by hand, documented in the README)

1. `launchctl bootout` the two old jobs (`com.gekkotron.kanban-main`, `com.gekkotron.kanban-sync`)
   and delete their plists from `~/Library/LaunchAgents`. Never run both setups at once: two ticks
   would open two `kanban-main` tabs.
2. Merge, restart the board, and turn **Autopilot** on in ⚙ Settings.
3. Close the old `kanban-main` tab in the `Kanban` project. In-flight workers are not lost: their
   state files are already in `agent-kanban/kanban_data/`, and the next tick opens `kanban-main` in
   the `agent-kanban` project with its first message already submitted, so it starts on its own;
   a notification says "kanban-main started".
4. Remove the `Kanban` project from super.engineering and delete the folder when ready.

## Left to the builder

How `runner.py` schedules (a single loop with two deadlines or two tasks), how the status is held in
memory (it resets on restart, which is fine), test layout inside `tests/autopilot/`, and the exact
Settings-section markup (reuse the dialog's field classes).
