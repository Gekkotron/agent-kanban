# Changelog

## Unreleased

### Fixed

- **Free worker slots are filled within a minute, not at the next hourly
  tick.** Raising a worker cap in Settings, or a worker finishing (its slot
  freed by the sync), started nothing until the hourly tick woke `kanban-main`.
  A capacity check now runs every 60 s without any model call: when a card can
  be claimed (a free slot overall and a project with Approved cards under its
  own cap) and that picture changed since `kanban-main` was last told, it runs
  the tick, which messages `kanban-main` only when it is idle. The same picture
  is never sent twice in a row, so a `kanban-main` that chose not to claim is
  not prompted every minute. Settings shows the last capacity check. The tick
  and the check share one lock and never message `kanban-main` together. Only
  hourly ticks count toward the main agent's fresh start
  (`KANBAN_MAIN_FRESH_EVERY`), and only they start one: a busy board does not
  clear its conversation more often.

- **A review blocked by a transient failure is retried.** The review runner
  moves a card to Blocked when Claude itself fails (`review: claude timed out`,
  `review: claude CLI not found`), and nothing tried again: the card and its
  kept worktree stayed Blocked until someone clicked Review & merge, even after
  its PR was merged by hand. Every ten minutes the board now looks at the
  Blocked cards the review blocked (`sweep_blocked_reviews`). A card whose PR
  is merged moves to Done. A transient block at least 15 minutes old, on an
  open PR, goes back to Testing and its review starts again in the blocked
  run's own mode (an `auto` review stays `auto`, a Review & merge click stays
  `button`), twice in a row at most and within the review's run budget; after
  that one comment says so and the card stays Blocked. An `auto` review whose
  project has since turned Auto-merge off is not retried (one comment says
  so): a retry never becomes an unattended merge. Real blocks (merge conflicts,
  review findings, a refused merge) are never retried. The sweep honours Pause,
  and a paused pass does not delay the next one; a GitHub error moves nothing.

- **The autopilot recovers after a super.engineering restart or a connection
  failure.** A restart gives every worker a new id, and the sync only knew the
  one saved when the worker started: it saw the worker as gone and never
  delivered the answers to its questions, so the card sat in In progress. The
  sync now finds the worker again (the only claude agent in the card's own
  worktree; never a guess when there are several) and saves its new `target`
  in the slot. The worktree cleanup was also one-shot: a worktree closed while
  its card was Blocked, or whose cleanup failed, was kept forever even after
  the card reached Done with its PR merged. Such entries are now checked again
  every hour (`cleanup_checked`): deleted once the card is Done, its PR merged
  and the checkout clean, and a failed cleanup is retried. A check that changes
  nothing posts no comment.

### Changed

- **The main agent starts fresh every few ticks.** kanban-main's conversation
  used to grow all day: every tick, worker report and reply stayed in it. Now,
  once it has had 6 ticks (`KANBAN_MAIN_FRESH_EVERY`; `0` turns it off), the
  next tick that finds it idle types `/clear` in its tab and sends its first
  message again with the tick. It never clears a busy agent or one with a
  prompt waiting; if `/clear` fails, the tick goes as usual, the board shows
  the error and the next tick tries again. After `/clear` it waits until the
  tab takes a prompt again, and a cleared conversation that could not get its
  first message gets it at the next tick, without a second `/clear`. The human's standing instructions
  and the main agent's open questions now live in
  `kanban_data/main-agent-notes.md`, which the brief tells it to keep up to
  date and read at every tick. The last tick before a fresh start asks it to
  write that file, and nothing is cleared until the file exists, so a
  conversation opened before this change keeps its instructions.
- **Auto-merge reads CI from GitHub.** A Testing card in an Auto-merge
  project no longer needs a worker to report its CI. When it has a `pr` link
  but no green worker status, the board checks the PR's CI on GitHub every
  minute and starts the automatic review once it is green. Red, pending, no
  checks or a failed lookup start nothing. Adding a `pr` link to a Testing card
  checks at once. A card is still auto-reviewed at most once per stay in
  Testing. The generated CLAUDE.md/AGENTS.md block now tells agents to
  `kanban_link(task_id, "pr", url)` when they move a card to Testing.
- **Card priority colours.** Priority has its own colours, apart from the
  theme accent, so it reads the same in Standard, Cyberpunk and Horizon.
  Each level is marked by more than colour, with the sidebar's project
  glyphs: `▲▲ CRIT` is a filled red chip, `▲ HIGH` a tinted orange chip,
  `▼ LOW` a hollow grey chip, and Normal has none. Critical cards get a red
  stripe, High an orange one. Size chips (S/M/L) are neutral instead of
  green/amber/red, and blocker labels use the Critical red. All chip text
  meets WCAG AA contrast on every card surface; a test checks it from the CSS.

### Added

- **Statistics.** A 📊 button in the top bar opens a Statistics dialog: cards
  finished, workers started, agent hours, PRs opened and PRs merged for Today,
  the last 7 and 30 days and All time, across every project or one. Each number
  says whether it is exact or an estimate (`~`, with the reason on hover); a
  bar chart shows the selected number per day over the last 30 days, and a
  per-project table filters on click. It reads only the board and the slot
  files (`GET /api/stats?project=&tz=`), never `gh` or `se`. Worker slots now
  record `ended` when they are released, so agent hours are exact from now on.

- **Approve from the card dialog.** A Backlog card's dialog shows an
  "Approve" button that moves it to Approved, recorded as you (as a drag
  would be). The dialog stays open and keeps unsaved edits; if the card was
  moved in the meantime, it says so and doesn't move it.
- **Worktree cleanup for finished cards.** After the kanban-sync releases a
  card's slot and the card reaches Done, Blocked or Cancelled, it cleans up the
  card's worktree once. It runs `se worktree delete` (never `--force`) when
  the card is Done, its PR is merged and the checkout has no uncommitted or
  unpushed work. Otherwise it runs `se worktree close`, which ends the session
  and keeps the files. It records `worktree_cleanup: deleted | closed | failed
  | gone` in the slot entry, comments the result on the card, and never
  touches a primary worktree or one outside the card's project. A failure
  never holds up the slot release.
- **Running workers in the sidebar.** Each project row shows a small
  "● N" pill with how many workers are running for it (the same workers the
  Agents panel lists); with the sidebar collapsed, the count sits on the
  project's mark. It updates with the Agents button. `GET /api/agents` gains
  `counts.workers_by_project` (project id → running workers).
- **Project description and goal.** Each project has a free-text description
  and goal, editable in the project dialog and through `POST`/`PATCH
  /api/projects` (`description` up to 4000 chars, `goal` up to 2000; `""`
  clears). MCP `kanban_projects` and `kanban_board` return them, and the
  CLAUDE.md block and the main agent's worker brief tell agents to read the
  goal before they file cards, so new work moves the project toward it.
- **Images on cards.** Paste a screenshot (Cmd/Ctrl+V) into an open card or
  the New task dialog, drop image files on it, or use "Add image". Cards show
  thumbnails (click for full size, x twice to remove) and the board shows an
  image count. PNG, JPEG, GIF and WebP, checked from the file itself; 10 MB
  each, 20 per card. Files live in `kanban_data/attachments/` next to the
  database (`KANBAN_ATTACHMENTS_DIR` to move them); `GET /api/tasks/{id}` and
  MCP `kanban_get` list each image's file path so agents can open it. New
  endpoints: `POST/GET/DELETE /api/tasks/{id}/attachments[/{aid}]`.
- **Project priority.** A Priority select in the project dialog: High, Normal
  (the default) or Low (`priority` on `PATCH /api/projects/{id}`; ▲ marks High
  and ▼ marks Low in the sidebar). The autopilot picks High projects' Approved
  cards first and Low projects' last, then by card priority, then oldest. While
  a High project has cards waiting and no worker running, `kanban claim` holds
  one slot of the total for it; Normal and Low only change the order. Running
  workers are never stopped. New `kanban queue` lists every Approved card in
  pick order, with the project's `problem` when it can't take work. Databases
  that had the earlier on/off "High priority" switch turned on come out as High.
  Restart the board after updating: until then it still shows the old switch,
  and saving a project from it fails once another process (the MCP server, the
  `kanban` CLI) has opened the database with the new code. Schema v13 drops
  the old `high_priority` column, from existing and fresh databases alike.
- **Live updates.** The board, the sidebar badges and an open card now update
  as changes happen, over a push-only WebSocket (`/ws`) that carries "what
  changed" and nothing else; the page reloads through the REST API. A small
  dot in the top bar shows the connection state. If the socket drops, the
  page falls back to polling every 10 s and reconnects with backoff. While
  connected it still refreshes every 60 s and when the tab becomes visible
  again. Cross-origin pages are refused unless listed in `KANBAN_CORS_ORIGINS`.
- **"Needs me" badges.** The sidebar shows ❓N next to each project with
  workers waiting on you, the "Needs me" chip shows the count for the current
  project, and the tab title carries the total, e.g. `(3) Kanban — Project`.
  The chip filter now ignores stale statuses.
- **Review & merge.** A "Review & merge" button on Testing cards with a PR,
  and a per-project Auto-merge toggle (runs once CI is green). A headless
  Claude reviews the PR, fixes blocking findings (max 2 rounds), merges as
  Gekkotron and moves the card to Done, or to Blocked with a reason. Knobs:
  `KANBAN_GH_USER` (default `Gekkotron`), `KANBAN_MERGE_METHOD` (preferred
  method, default `merge`), `KANBAN_REVIEW_MODEL`, `KANBAN_REVIEW_MAX_CONCURRENT` (default `1`).

### Fixed

- **Card and Statistics dialogs no longer glitch on live updates (T-351).**
  Two live updates close together could make the card dialog show the older
  answer, e.g. a card back in Backlog with its Approve button although it was
  already Approved; an answer older than the one on screen, or than a later
  open, is now dropped. A refresh redraws only the sections whose data changed,
  so text you are selecting in the activity, a hovered image and an armed
  "Remove?" survive a worker's comment. The empty divider above Approve (doubled
  at narrow widths) is gone. The top bar's task count, which stayed at "—",
  works again: the Statistics dialog had reused its function name, so every
  board refresh and search keystroke redrew the Statistics dialog instead.
  Statistics now opens on "Loading…" rather than "Couldn't load statistics",
  keeps an open project list and focus when the numbers have not changed, and
  drops an older answer after a quick project switch.
- **`make update` waits up to 60 s for the board.** It gave up after 10 s,
  so a board that took 20 s to load was reported as failed although the
  restart worked, with a "Failed to connect" line for every try. It now
  prints one "Waiting for the board…" line with a dot every 2 s, and the wait
  is set by `KANBAN_UPDATE_WAIT` (seconds). When the wait runs out it still
  exits 1 and points to the log.
- **Review fix rounds push on repos with a pre-push hook.** The review runner's
  checkout had no dependencies, so a hook that runs tsc, lint or tests failed
  (`npx tsc` even fetched an unrelated package) and the card went to Blocked.
  Before a fix round, and again before its push when the lockfile changed, the
  runner now installs the checkout's Node dependencies with the lockfile's
  frozen install (`npm ci`, `pnpm install --frozen-lockfile`, yarn, bun),
  using the shared package caches. The push never uses `--no-verify`: a hook
  that fails on a real test still blocks the card, now with the end of the
  hook's output instead of its first 300 characters.

- **A click outside a dialog no longer closes it.** The task detail, New
  task, project and Settings dialogs closed on any click on the dimmed
  background, which threw away unsaved edits. They now close only with ×,
  Cancel, Save or Esc. Esc in one of their text fields first leaves the
  field; press it again to close. The read-only Agents panel still closes on
  an outside click.
- **A board refresh keeps your place.** Every refresh (live update, the 60 s
  safety reload, 10 s polling while offline) rebuilt the columns, so each
  column you had scrolled jumped back to the top. Each column now keeps the
  card you were reading at the same place on screen, even when a card is
  added or moved above it; the board keeps its sideways scroll. A column read
  from the top stays at the top, and switching project still opens at the top.
- **Switching project during a refresh opens the new project at the top.** A
  refresh of the old project that answered after the switch was drawn anyway:
  the old board flashed (or stayed, under the new project's name) and the new
  project kept its scroll. An answer for a project you have left is now
  dropped, and the board keeps its scroll only when it redraws the same
  project.
- **Finished workers free their slots without kanban-main.** The 60 s
  autopilot sync now releases a running slot whose card is in testing with a
  PR link, blocked, uat, done or cancelled (the main agent's tick step 2), so
  a missed "finished" message no longer keeps a project at its cap. The hourly
  tick also wakes `kanban-main` when super.engineering reports its turn idle
  (`phase: idle`) even though its `state` stays `working` while it waits on
  agents it launched, and `/api/agents` no longer lists a worker on a done,
  uat or cancelled card as running.
- **Review & merge works on squash-only repositories.** The review read no
  repository settings and always merged with a merge commit, so GitHub
  refused every merge on a repo that allows only squash ("Merge commits are
  not allowed on this repository") and the card went to Blocked. It now uses
  `KANBAN_MERGE_METHOD` when the repository allows it, else the first of
  merge commit / squash that it does allow; a rebase-only repository blocks
  before the review instead of after it.
- **The header fits narrow windows.** Below about 1600 px the header ran past
  the right edge, so "+ Task", Refresh, Snapshot and, at 1024 px, the icon
  buttons were off-screen. It now wraps: title and actions on the first row,
  search, filters and Auto-merge on a second (sized from the room beside the
  sidebar, open or collapsed). On phones the search gets its own row, the
  filter chips scroll sideways instead of disappearing, and the action
  buttons wrap. The collapsed sidebar no longer clips its toggle, and a
  phone-width column fits on screen. Wide windows keep the one-row header.

## 0.2.0 — 2026-09-25

This release comes from running the board daily with Claude Code agents for
four and a half months across several projects — hundreds of cards and
agent sessions, and one autonomous Claude-implements / Codex-reviews
pipeline. Almost every item below maps to something that went
wrong there.

### Fixed

- **Polling rules no longer fire every minute on the same card.** A
  `task_idle` rule (e.g. "blocked for 7 days → priority high + comment")
  re-applied itself on every tick for as long as the card stayed put; one
  database collected ~750k identical history rows in four months, card
  modals froze and `kanban_get` overflowed agent context. Polling rules now
  act once per stay in a column (`rule_firings`), `set_priority` to the
  current value is a no-op, and updates that change nothing write no history.
  Clean up an affected database with `maintenance dedupe-history`.
- **Moves made over MCP trigger rules and webhooks.** `kanban_move` wrote
  straight to SQLite, so the rule engine only ever saw drag-drops in the UI —
  an agent approving a card never launched anything. The server now tails
  `task_history` (event feed) and dispatches every change, whoever made it:
  UI, REST, MCP agents, scripts importing the store, the rule engine itself.
- **A card created directly in a column counts as arriving there**
  (`task_moved` with `from_status: null`). Cards an agent filed straight into
  Approved used to wait forever.
- **`KANBAN_DB` is honoured** by the store (documented before, ignored in
  code), and **`KANBAN_ACTOR` by the MCP server**.
- `POST /api/tasks` with malformed `links` returned 500 (`KeyError: 'type'`);
  it is a 400 with a readable message now. Links/blockers on unknown tasks are
  404s, unknown blocker ids and dependency cycles are rejected.
- Concurrent requests could hit `sqlite3.InterfaceError` on the shared
  connection (`GET /api/board`); all store access is serialised now.
- Writes from two processes (the web server and an MCP server, or two MCP
  servers) could fail instantly with "database is locked": transactions
  started with a deferred `BEGIN`, read, then tried to write, and SQLite does
  not wait in that case. Write transactions now start with `BEGIN IMMEDIATE`
  and wait up to 15 s for the other writer.
- The external blocker could not be cleared from the UI (empty field was sent
  as "leave unchanged"). `""` clears it in the UI, REST and MCP.
- Reordering a card inside its column reset its "in column since" time and
  wrote a history row; drag-drop indexes now renumber the column instead of
  producing duplicate positions.
- `run_command` processes were in the server's process group — restarting
  the kanban (or launchd) killed running agents — and without `log_file`
  their output went to `/dev/null`. They get their own session, a UTF-8
  locale when launchd provides none, and a default log file.
- The HTTP MCP endpoint used fastapi-mcp's deprecated `mount()`, which served
  SSE at `/mcp` although the docs said streamable HTTP.
- The Cursor setup in the docs pointed at the wrong config file.

### Added

- **Archive**: `archived_at` on tasks, `POST /api/tasks/{id}/archive`, an
  `archive` rule action, an Archive button in the card and "· N archived" in
  the top bar. Archived cards leave the board and keep their status.
  (Archiving by `move_to cancelled` made done work look abandoned; run
  `maintenance restore-archived` to fix old data.)
- **Assignee** over REST (`POST /api/tasks/{id}/assign`), MCP
  (`kanban_assign`), rules (`assign` action) and editable in the card dialog.
- **Rule engine**: `blockers_done` trigger (with optional `resolved_statuses`),
  `task_idle` in `hours`/`minutes`, rule-level `repeat_every` and
  `wip_limit` (polling rules), `project_id` lists, a top-level `"paused": true` kill switch
  (also `POST /api/automation/pause` and ⏸ in the top bar), a loop guard for
  reactive rules, and invalid rules are skipped instead of disabling the file.
- **`run_command`**: one process per card and rule at a time,
  `max_concurrent` with a queue, `max_runs` (block the card instead of the
  N+1-th launch; a person moving it out of Blocked resets the count — rules
  and agents don't), exit code 75 = "try again later", not counted. Queued
  and running jobs are stored in the database: a server that stops leaves
  working agents alone and starts nothing new; the next one re-attaches to
  them (pid and process start time must match) before resuming the queue in
  order. Jobs whose rule isn't loaded are kept and listed, not dropped. Running
  and queued commands are listed in `/api/automation/status`, and cards show
  `▶ agent` while one runs.
- **Agent launcher v2** (`examples/agent-launcher/launch-claude.sh`):
  preflight (card still approved, `claude` found and logged in), per-card
  lock, explicit `--mcp-config` + `--strict-mcp-config`, `--permission-mode
  dontAsk`, hard timeout that kills the whole process tree (and cleans up
  whatever the agent left running), optional model per card size, optional
  gate command, and a card blocked with the reason when the agent leaves it
  behind — only if nobody has moved it since. Usage limits are recognised
  from the CLI's error output, not from any "429" in token counts. Covered
  by tests with a fake `claude`.
- **MCP**: `kanban_assign` and `kanban_history` (16 tools); `kanban_get` returns
  the newest 30 history rows plus `history_total`; mutating tools answer with a
  short card and a `url`; `kanban_move(expected_from=…)` refuses to act on a
  card someone else just moved; `KANBAN_PROJECT_ID` scopes list/search/board;
  `KANBAN_MCP_HUMAN_ONLY` (default `done`) — agents stop at `testing`.
  Arguments are strict: `project=`/`body=`/`column=` are errors that name the
  right parameter (they used to be dropped silently, creating empty cards);
  status names accept `"In progress"`, `"Testing"`, Russian column names.
- **`python -m kanban_mcp.connect <dir> --project <id>`** and
  `POST /api/projects/{id}/connect`: write/merge `.mcp.json` and refresh the
  CLAUDE.md block (and AGENTS.md). An existing entry keeps its name and your
  settings; only the code path, database and project are updated. The
  new-project wizard offers it.
- **`python -m kanban_store.maintenance`**: `doctor`, `dedupe-history`,
  `restore-archived`, `vacuum` — dry-run by default, backup before `--apply`.
  `dedupe-history` only removes identical automation rows less than
  `--window-minutes` (5) apart with nothing else in between; `doctor` also
  flags `.mcp.json` files whose `KANBAN_DB` points at another database.
- REST: `X-Kanban-Actor` header, `GET /api/tasks/{id}/history` (paged),
  `history_limit` on `GET /api/tasks/{id}`, `expected_from` on moves (409),
  `status`/`created_at`/`running` on every board card, `project_id` alias on
  `/api/board`, `comment` alias for `text`, SSE at `/sse`.
- UI: card links `/t/T-042` and `/p/<project>/t/T-042` (click the id in the
  dialog to copy), "time in column" chips, history in local time with a note
  about older rows, critical priority and XL size.
- PLAN.md import: skips template placeholder lines, strips markdown from
  titles, shortens titles over 120 characters (full text in the description),
  refuses CLAUDE.md/AGENTS.md as plan sources; re-importing a file imported
  by v0.1 recognises the old spellings instead of duplicating cards.
- CI: pytest on Python 3.12 and 3.13.

### Changed

- **Webhook and rule events come from the event feed**, ~1 s after the change
  (immediately for changes made through this server). Moves by MCP agents and
  scripts are now delivered too. Payloads include `actor`, and the task
  carries its newest 20 history rows plus `history_total` instead of the full
  history. Bulk writers (`KANBAN_EVENTS_QUIET_ACTORS`, default
  `plan-import,maintenance`) trigger neither webhooks nor rules.
- The generated CLAUDE.md block is MCP-first: agents file new work with
  `kanban_create`, and the block says plainly that PLAN.md is a one-shot
  import (it used to promise a sync that did not exist).
- MCP `kanban_move`/`kanban_create`/`kanban_update`/`kanban_pull` answer
  with a short card (pull: the full card with 10 history rows) instead of the
  full card with its entire history.
- HTTP MCP: streamable HTTP at `/mcp`, SSE moved to `/sse`. HTTP MCP
  clients are treated as agents: `KANBAN_MCP_HUMAN_ONLY` applies, changes are
  recorded as `agent:mcp-http` (or the client's `X-Kanban-Actor`), and
  host-side endpoints (file pickers, CLI login, writing into project folders),
  creating/editing projects and the pause switch are not exposed as tools.
- REST request bodies reject unknown fields (422) instead of ignoring them;
  `priority` accepts `critical/high/normal/low` (`medium` → `normal`),
  `size` `S/M/L/XL`.
- Agents calling `kanban_move(…, "done")` get an error by default; set
  `KANBAN_MCP_HUMAN_ONLY=""` to allow it.
- The MCP server no longer creates a database: if `KANBAN_DB` points at a
  file that doesn't exist, every tool returns an error saying so (instead of
  the agent working on a new, empty board).
- The launcher now stays in the foreground while the agent works (the kanban
  tracks the process); scripts written for v0.1 that exit immediately still
  work but lose de-duplication and `max_concurrent`.
- `launchd` template: fuller `PATH` and `LANG=en_US.UTF-8` for `run_command`.

### Upgrading from 0.1.x

1. **Before restarting a server that has `run_command` rules**, look at
   `rules.json`: moves made over MCP (and cards created straight into a
   column) now trigger rules too. If unsure, add `"paused": true` first and
   un-pause when you've checked what will fire.
2. Pull, then `uv sync` (or `pip install -r requirements.txt`) and restart the
   server. The schema migrates itself (v5: `tasks.archived_at`,
   `rule_firings`, `command_runs`, `command_jobs`); v0.1 servers keep working
   on a migrated database.
3. `KANBAN_DB` is honoured now (v0.1 silently used `<repo>/tasks.db`). Check
   the value in every `.mcp.json` and in the launchd plist — `doctor` flags
   `.mcp.json` entries that point at a different database.
4. `python -m kanban_store.maintenance doctor` — it reports history spam,
   done cards relabelled as cancelled, archive rules that do that, projects
   without `.mcp.json` and `.mcp.json` files pointing at another database.
   Each finding names the fix command; the fixing commands are dry runs until
   you add `--apply` and make a backup first. Run `restore-archived` only once
   the server runs v0.2 (a v0.1 server doesn't know about archiving and its
   old rule would relabel the cards again), and `vacuum` with the server stopped.
5. In `rules.json`, replace `"action": {"type": "move_to", "status":
   "cancelled"}` archive rules with `{"type": "archive"}`, and consider
   `max_concurrent`/`max_runs` on `run_command` rules.
6. HTTP MCP clients configured for SSE at `/mcp` → use `/sse`, or switch them
   to streamable HTTP at `/mcp`.
7. Re-run `python -m kanban_mcp.connect <dir> --project <id>` in each project
   to point it at this checkout and refresh the CLAUDE.md block.

## 0.1.2 — 2026-05-11

- uv quickstart: `pyproject.toml` + `uv.lock`, one command from clone to UI.
- HTTP MCP endpoint via fastapi-mcp for Cursor, new Cline and MCP Inspector.
- Integration docs for Cursor, Cline (HTTP) and MCP Inspector.

## 0.1.1 — 2026-05-09

- QUICKSTART, auto-launch agent pipeline example, automation status endpoint.
- Agent workflow rules in the generated CLAUDE.md block; `KANBAN_ACTOR` in
  MCP examples; theme/profile screenshots.

## 0.1.0 — 2026-05-09

- Initial open-source release: multi-project board, REST + OpenAPI, stdio MCP
  server, inbox watcher, PLAN.md import, automation rules, webhooks.
