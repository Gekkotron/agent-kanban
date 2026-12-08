# Rust rewrite (T-325) — design

New project: **Kanbot** (repo `Gekkotron/Kanbot`; crate and binary `kanbot`).
Name, owner, public visibility and MIT license confirmed by the human on 2026-12-08.

## Intent

Rebuild the board as one Rust program in a new public repository with no trace of
the fork. In the human's words, the reasons are: **lower memory and CPU, more tests,
no Python, and an easier install.** They also asked to drop unused features, improve
the rest, simplify the code, split the biggest files and add unit tests. They named
one concrete pain: **the main tick is too long.** They left the remaining
improvements to the builder ("all improvements you can see").

Today's baseline on the human's Mac: the board takes 32 MB, and every Claude
session starts its own `python -m kanban_mcp` (9 running now, 6 to 34 MB each).
Each review run is another Python process (14 MB). The hourly tick wakes an LLM
agent that runs a 157-line checklist.

## Goals

1. **One binary, `kanbot`**, with no runtime dependency to install. Subcommands:
   - `kanbot serve`: board, REST, WebSocket, `/mcp`, autopilot
   - `kanbot mcp`: stdio MCP server for Claude Code
   - `kanbot review <card> <mode>`: the review runner, started by the server
   - `kanbot connect`
   - `kanbot doctor`, `kanbot vacuum`
   - `kanbot service install|uninstall|status`

   The browser files are embedded in the binary.
2. **Drop-in for the live board.** It opens the existing `tasks.db` in place and
   keeps every REST path, status code and `{"detail": ...}` error body that agents
   use. It also keeps the 16 `kanban_*` MCP tool names and arguments, the
   `X-Kanban-Actor` header and the `/ws` messages. Workers and reviewers already
   running keep working across the switch.
3. **The board starts workers itself.** No LLM main agent (see "Dispatcher").
4. **Smaller and tested.** Target: no source file over about 400 lines, unit tests
   for every module with logic, and API and MCP tests on a throwaway database.
5. **Easy install:** prebuilt binaries for macOS (arm64, x86_64) and Linux (x86_64,
   arm64) on GitHub Releases, plus a one-line install script and
   `cargo install kanbot`. `kanbot service install` sets up launchd (macOS) or a
   systemd user unit (Linux).
6. **Measurable gains**, checked before the switch:
   - board idle RSS under 20 MB and idle CPU near 0
   - `kanbot mcp` RSS under 8 MB
   - review runner under 10 MB, not counting the `claude` it starts

## Non-goals

- Rewriting the browser code in Rust/WASM. It stays plain JavaScript (ES modules,
  no build step, no Node for users). WASM would not save memory on the Mac,
  because the browser runs the page either way.
- Windows support. The autopilot depends on super.engineering, which is macOS.
- Postgres, multi-user, auth, GitHub Issues import: none of these is built today,
  and none is added.
- New product features beyond the dispatcher and the cleanups listed here.

## Anti-goals (failure even if it "works")

- The switch breaks a running worker, a queued review, or an agent's MCP calls.
- Any card, history row, attachment or project setting is lost or changed by the
  switch.
- The new repo contains the fork's history, its upstream owner's name, a home path
  (`/Users/...`) or the human's real name. Authorship is **Gekkotron** throughout.
- The rewrite grows features back (rules engine, webhooks) "because they were
  easy to port".

## Constraints

- **The database is shared.** The board and every `kanbot mcp` process open the
  same SQLite file. WAL, `foreign_keys=ON`, busy timeout 15 s, and every write in
  `BEGIN IMMEDIATE`.
- **Timestamps** keep the exact format `2026-12-08T10:11:12+00:00` (1 s
  resolution, `+00:00`), because SQL compares them as strings. The one exception
  is the slot `started`/`ended` fields imported from JSON, which used `Z`;
  normalize on import.
- **Schema:** the Rust code runs the same idempotent v2..v13 chain, so a v13
  database is a no-op. New tables come in **v14** (below) and are additive only,
  so the Python board can still be started on the same file as a rollback.
- **The license** stays MIT. The browser code, the CLAUDE.md block and the brief
  templates are carried over from the MIT-licensed project, so LICENSE keeps the
  line `Copyright (c) 2026 agent-kanban contributors` and adds
  `Copyright (c) 2026 Gekkotron`. Neither line names the original fork. No README
  text mentions it.
- **External tools** (`se`, `gh`, `git`, `claude`) are called as subprocesses,
  never linked, and always go through one `Cmd` trait so that tests can fake them.
- No Docker anywhere, and CI runs no emulators.

## Approaches (decided)

- **A. Build in the new repo, switch over once (chosen by the human).** The Rust
  binary is built in phased PRs while the Python board keeps running untouched.
  At the end comes a parity test on a copy of the live `tasks.db`, then one
  switch of the launchd service.
- B. Replace piece by piece behind the live board, with Rust proxying unported
  routes to Python. Rejected: it runs both programs for weeks (more memory, the
  opposite of the goal) and needs throwaway glue code.
- C. Rust for the server only, Python autopilot kept for now. Rejected: Python
  stays installed, so no easy install, and the autopilot is the part being
  redesigned.

## What is cut

None of these shows up in the live board's data: no `rules.json`, no
`webhooks.json`, an empty inbox, and every `rule_firings`/`command_runs` row is a
built-in review key.

| Cut | Replaced by |
|---|---|
| User rules engine (`rules.json`: task_idle, WIP limits, run_command, …) | nothing; the review job queue stays as built-in code |
| Pause flag inside `rules.json` | `settings.automation_paused` (0/1); same `POST /api/automation/pause` |
| Outbound webhooks | nothing |
| Inbox folder watcher | nothing (cards come from UI, REST, MCP, plan import) |
| `/sse` MCP endpoint and the auto-generated "every REST route as a tool" bridge at `/mcp` | `/mcp` streamable HTTP serving the same 16 `kanban_*` tools as stdio |
| LLM `kanban-main` agent: `tick.py`, `/clear` fresh starts, notes file, brief messages, `scripts/kanban`, `slots.py` CLI, `KANBAN_LEGACY` | the dispatcher |
| JSON slot files `*-main-agent-state.json`, `sync-state.json`, `.kanban-slot.lock` | `workers` and `worker_sync` tables (v14), imported once |
| `POST /api/autopilot/tick`, `/api/agents` `main` field | `POST /api/autopilot/run` (one sync + dispatch pass) |
| Git source (`/source/git`, token in `.env-secrets`, "issue import in a future release") | nothing |
| Maintenance `dedupe-history`, `restore-archived` (one-off repairs for damage from the old rules engine) | nothing; `doctor` and `vacuum` stay |
| `examples/` (agent-launcher, LLM tool-calling demos), `seed/`, `com.agent-kanban.app.plist`, `scripts/install_launchd.sh`, `scripts/update.sh`, Python packaging | `kanbot service install`; the release installer |
| `docs/openapi.yaml` (hand-kept) | OpenAPI generated from the code (`utoipa`) at `/openapi.json` |

## What stays (behavior from the appendices, unless changed here)

Board and projects (9 columns, drag-drop, archive, blockers, links, attachments),
REST API, `/ws` live updates, MCP (stdio and `/mcp`), `connect`, plan import,
statistics, settings, autopilot sync and worktree cleanup, review & merge with
Auto-merge, Claude auth indicator, folder and file pickers, snapshot, themes and
profiles, keyboard shortcuts, status aliases (including the Russian ones).

## Design

### Layout

One crate with a library and a binary (`src/main.rs` only parses the CLI). The
modules mirror the areas, one file per concern:

```
src/
  main.rs                 clap: serve | mcp | review | connect | doctor | vacuum | service
  config.rs               env + defaults + data dir
  domain/                 pure, no I/O: status.rs (normalize, aliases), priority.rs,
                          ids.rs, actor.rs, links.rs, ci.rs (ci_state, both inputs),
                          glob.rs (sensitive patterns), question.rs (QUESTION FOR HUMAN)
  store/                  rusqlite: mod.rs (pool, tx helper), migrate.rs (v2..v14),
                          tasks.rs, projects.rs, history.rs, attachments.rs,
                          blockers.rs, settings.rs, agent_status.rs, workers.rs, jobs.rs
  api/                    axum routers: board.rs, tasks.rs, projects.rs, sources.rs,
                          attachments.rs, settings.rs, autopilot.rs, review.rs,
                          stats.rs, system.rs, errors.rs (detail bodies), actor.rs
  live/                   ws.rs (hub, origin check), tail.rs (history tail -> messages)
  mcp/                    tools.rs (16 tools), args.rs (strict args + hints), stdio.rs,
                          http.rs, connect.rs (.mcp.json + CLAUDE.md block)
  autopilot/              sync.rs, relay.rs, cleanup.rs, dispatch.rs, brief.rs,
                          caps.rs (caps, pick order, hold rule), runner.rs (loops)
  review/                 queue.rs (jobs: one per card, FIFO, cap, restart re-attach),
                          flow.rs, ci.rs, fix.rs, merge.rs, claude.rs, deps.rs
  plan/                   parse.rs, import.rs, scan.rs (candidates)
  stats.rs
  ext/                    cmd.rs (Cmd trait + real impl), se.rs, gh.rs, git.rs, claude.rs
  maintenance.rs          doctor, vacuum
  service.rs              launchd plist / systemd unit
static/                   index.html, css/*.css, js/*.js, vendor/Sortable.min.js
templates/                worker-brief.md, claude-md-block.md, plan.md
```

Crates (builder may adjust):
- tokio, axum (with `ws`)
- rusqlite (bundled SQLite) with r2d2/r2d2_sqlite
- serde/serde_json, clap, tracing
- rmcp (stdio and streamable HTTP)
- rust-embed, utoipa, chrono/chrono-tz, regex, sha1/sha2, reqwest (for the
  stdio MCP's kick only), directories

### Data and configuration

- **Data dir:** `KANBAN_DATA_DIR`, else the OS data dir (`~/Library/Application
  Support/kanbot` on macOS, `$XDG_DATA_HOME/kanbot` on Linux). It holds
  `tasks.db` (unless `KANBAN_DB` is set), `attachments/` (unless
  `KANBAN_ATTACHMENTS_DIR` is set), `logs/` and `runs/`.
- Every env var the appendices list for kept features keeps its name and meaning.
  Variables for cut features are ignored.
- **The human's install** sets `KANBAN_DB` and `KANBAN_DATA_DIR` to the existing
  repo paths, so nothing moves. `kanbot service install --env KEY=VALUE ...`
  records them in the service file.
- **Identity** is no longer hardcoded. Before, it was baked into the code and
  briefs. Now `KANBAN_GH_USER`, `KANBAN_GIT_NAME` and `KANBAN_GIT_EMAIL` have no
  default in the public build. Without them:
  - The autopilot reports "set KANBAN_GH_USER ..." as a project problem.
  - Review & merge refuses with that reason.
  - The brief omits the commit-identity line.

  The human's service file sets all three to Gekkotron. The `Co-Authored-By` line
  in the brief and the fix prompt comes from `KANBAN_COAUTHOR`
  (default `Claude <noreply@anthropic.com>`).

### Schema v14 (additive)

- `workers`:
  - key: `id` INTEGER PK; `task_id` FK cascade, indexed
  - from the slot file: `project_id`, `label`, `worktree` (abs path), `branch`,
    `target` (se stable id), `pr`
  - `state`: running|done|blocked|cancelled
  - times: `started`, `ended`
  - `released_by`, `worktree_cleanup`, `cleanup_checked`
  - `gone_since`: first sync pass that found no worker, NULL otherwise

  One row **per start**: a card started again gets a new row, and its current
  worker is its newest row. Stats count every row, so restarted cards are no
  longer undercounted. Today the slot file overwrites the old entry.
- `worker_sync`: `task_id` PK, `pushed`, `pushed_at`, `q_key`, `q_at`,
  `relayed` (JSON array), `delivered`, `last_state`, `pr_url`, `pr_number`, `ci`.
  This is today's `sync-state.json` memo.
- `settings` gains `automation_paused`.
- **One-time import** at the first `serve`: if `workers` is empty and
  `<data dir>/*-main-agent-state.json` exist, every entry with a `worktree` is
  inserted. The card id is the key and the project comes from the card. Then
  `sync-state.json` is imported into `worker_sync`. The JSON files are left
  untouched (rollback). The import is logged and idempotent.
- Stats read `workers` in place of the slot files; everything else in stats is
  unchanged.

### Dispatcher (replaces the hourly LLM tick)

**When it runs:**
- when a card's status changes to `approved` (seen by the history tail)
- after every sync pass (60 s)
- when settings or project caps change
- when a worker is released
- on `POST /api/autopilot/run`

It never runs while the autopilot is off or paused. Runs never overlap: if a run
is due while one is active, it runs once more after it.

**One run:**
1. **Projects.** Take projects that are not archived and not in
   `KANBAN_AUTOPILOT_EXCLUDE`. Each gets its repo path, se project id (from
   `se workspace list --json`, primary items) and target branch
   (`git symbolic-ref`, fallback `main`). It may also get a `problem`:
   - no path
   - repo not in super.engineering
   - missing gh user

   A project with a problem gets a warning (`⚠ autopilot: <problem>`) on its
   project row in the UI, from the `problem` field in `GET /api/projects`. It
   gets no card comment, and its cards are skipped.
2. **Reconcile.** Release every running worker whose card went back to `approved`
   or `backlog` as `cancelled`. This used to be the LLM's job.
3. **Queue.** Take Approved cards in pick order: project priority, then card
   priority, then oldest `moved_at`. For each card, claim it if the caps and the
   hold rule allow (appendix A, 1.6, unchanged). Otherwise skip the rest of that
   project, or stop at the total cap.
4. **Start one card:**
   - **Claim.** Insert a `workers` row in `running` (in the same transaction as
     the cap check). Then move the card `approved → analyst`
     (`expected_from: approved`, actor `autopilot`, comment
     `autopilot: claimed, starting a worktree`). If the move is refused, delete
     the row and skip the card.
   - **Brief.** Render `templates/worker-brief.md` (today's "Worker brief" block,
     verbatim apart from the identity variables) from the card, the project and
     the target branch. Write it to `<data dir>/briefs/<card>.md`.
   - **Create.**
     `se worktree create --project <se_project> --from-file <brief> --label "<card> <short title>" --provider claude --background --json`.
     Short title: first 40 chars of the title, cut at a word.
   - **On success:** store the worktree path and target from the JSON answer
     (the builder checks the real output shape first). Store the branch from
     `git -C <worktree> rev-parse --abbrev-ref HEAD`, which the sync needs for
     `gh pr list --head`. Comment
     `autopilot: worker started in worktree <basename> (label "<label>")`.
   - **On failure:** move the card `analyst → approved` with
     `autopilot: could not start a worker: <error>`, delete the row, and add a
     toast-level entry in `/api/autopilot/status.last_error`.
5. **Dead workers.** The sync sets `gone_since` when it finds no worker and
   clears it when it finds one. A running worker gone for **15 minutes** whose
   card is still in `analyst` or `in_progress` is handled as follows:
   - its card moves to `blocked` (`autopilot: the worker is gone (no agent in <worktree> for 15 min)`)
   - its row is released `blocked`

   15 minutes covers a super.engineering restart, after which the sync re-finds
   workers.

Worker questions keep going to the card exactly as today (relay in appendix A,
1.4). Nothing answers them except the human.

**Writes and status:**
- Actors: dispatcher writes use `autopilot`; sync writes keep `agent:kanban-sync`.
  `autopilot` joins the machine actors.
- `GET /api/autopilot/status` becomes
  `{enabled, paused, sync:{last_at,last_result,last_error,running}, dispatch:{...same}}`.
- The Settings dialog shows the two lines and a **Run now** button. Its
  kanban-main line and its Tick now button are removed.

### Sync, cleanup, review

Each keeps the behavior in the appendices, with these changes:
- **State lives in the v14 tables**, not JSON files, and every read-modify-write
  is one SQLite transaction, which replaces the file lock.
- **One shared helper each** for `pr_url` and `ci_state`. Today there are 4 and 2
  copies with different priority orders.
  - `pr_url` order: worker row `pr`, card `pr` link, agent status `pr_url`, then
    `gh pr list --head <branch>`.
  - `ci_state` stays two functions over two inputs (`statusCheckRollup` and
    `gh pr checks` buckets) in one module, with tests for both.
- **The review job** is `kanbot review <card> <button|auto>`, started by the server
  in its own session, with the same queue semantics (one per card, FIFO, cap
  `max_reviewers`, `max_runs=3`, exit 75 not counted, re-attach by pid and start
  time after a restart). It uses the existing `command_jobs`/`command_runs` tables
  under the same key `builtin:review`, so a review queued by Python survives the
  switch.
- **Auto-merge dedupe** keeps `rule_firings` (`builtin:review-auto`, anchor
  `moved_at`), the table's only remaining use.
- **Event-driven:** the history tail calls `maybe_auto_review` on moves to
  testing, as today. The 60 s GitHub CI sweep stays.

### Live updates

- `/ws` is unchanged: `hello`, then data-free messages, and the browser refetches.
- **History tail:** instead of polling `max(id)` every second, `serve` checks
  `PRAGMA data_version` every second, a cheap check that does nothing when no
  other process wrote. It reads new history rows only when that value changes.
- `kanbot mcp` also sends a best-effort `POST /api/_kick` to `KANBAN_URL` after
  each write, so agent changes show up at once. The tail is the fallback.

### MCP

- **The 16 tools** keep their names, arguments, defaults, `{ok,data|error}`
  envelope, strict-argument errors with hints, and the human-only rule
  (appendix B, section 3). Tool descriptions are carried over verbatim.
- **`/mcp`** serves the same tools over streamable HTTP. Actor: `X-Kanban-Actor`,
  else `agent:mcp-http`. The old bridge's auto-generated tool names are not kept:
  every client on the human's machine (`~/.claude.json` and each project's
  `.mcp.json`) uses stdio, so nothing calls them.
- **`kanbot connect <dir> --project <id>`** (and `POST /api/projects/{id}/connect`)
  writes the entry with `command: <abs path of kanbot>`, `args: ["mcp"]` and the
  same env keys. It recognizes and rewrites old entries whose args mention
  `kanban_mcp`, so the switch is one `connect` per project. The CLAUDE.md block is
  carried over verbatim; its board URL comes from `KANBAN_URL`, no longer
  hardcoded.
- **`kanbot connect --all`** reconnects every project with a path, and
  `--user-config` also rewrites the `agent-kanban` entry in `~/.claude.json`.
  It shows a dry run first, then needs `--apply`.

### Browser

Same look and behavior, minus the cut features. Changes:
- **`app.js` (2,800 lines)** becomes about 12 ES modules under `static/js/`
  (split in appendix B, 5.2). Shared `state` and a tiny event bus live in
  `core.js` to avoid import cycles.
- **`styles.css` (2,400 lines)** becomes area files under `static/css/`, loaded by
  `index.html` with `<link>` tags, in the same order as today's file so the
  cascade is unchanged.
- **Removed:** the kanban-main row in the agents panel, Tick now, the Git source
  tab, and the automation status details the UI never read (only `paused`
  remains).
- **New:** a project-row warning for autopilot problems, and Run now.
- **Pure helpers** (route parsing, filters, age labels, error formatting) get
  unit tests with `node --test` in CI only. Users never need Node.

### Simplifications the builder should keep

- **Validation:** one `parse_*` function per domain value (status, priority,
  size, link type, project priority), used by REST and MCP alike. No duplicated
  error texts.
- **Errors:** one error enum mapped to HTTP status plus `{"detail": msg}` in one
  place.
- **Time:** one `now_iso()`.
- **Machine actors:** one `is_machine_actor`, also used by stats.
- **External commands** go through `ext/` and nothing else spawns processes.

## Testing

- **Unit tests** in every module with logic. Must cover:
  - status normalization and aliases
  - column placement
  - id allocation
  - human-only rule and strict-argument hints
  - plan parser
  - sensitive-file glob (including `*` crossing `/`)
  - `ci_state` (both inputs)
  - `extract_question` and relay answer selection
  - caps, pick order and hold rule
  - cleanup `decide`
  - dispatcher steps with a fake `Cmd`
  - review flow with fake `gh`/`git`/`claude` (each Block path, fix rounds,
    usage limit, head moved, auto-merge gate)
  - stats intervals and exactness
- **Store tests** on a temp database, including the migration from a v13 fixture
  to v14 and the JSON slot import.
- **API tests** with axum `oneshot` on a temp database, one per route: status
  code and body shape.
- **MCP tests** for every tool, through the rmcp in-process client.
- **Contract fixtures.** Before the Python board is retired, record response
  bodies from it on a fixture database for every read route and MCP tool.
  Commit them, and have tests compare the Rust responses field by field (keys and
  types; values where deterministic).
- **CI** (GitHub Actions, ubuntu and macos):
  - `cargo fmt --check`
  - `cargo clippy --all-targets -- -D warnings`
  - `cargo test`
  - `node --test static/js`
  - release builds on tags

## Delivery (PRs in the new repo)

1. **Scaffold:**
   - Cargo project, CI, LICENSE, README, CONTRIBUTING
   - `docs/ARCHITECTURE.md` and `docs/BEHAVIOR.md`, written for the public from
     this spec and its appendices: no mention of the fork, the old project or
     the human's machine. This spec stays in the old repo.
2. **Domain + store + migrations (v14) + slot import**, plus `doctor`/`vacuum`.
3. **REST API + `/ws` + history tail + embedded static files**, with the browser
   carried over unchanged. Usable on a copy of the database.
4. **Browser split** into modules and CSS files, the UI removals and additions,
   and JS tests.
5. **MCP** stdio + `/mcp` + `connect`.
6. **Autopilot:** sync, relay, cleanup, dispatcher.
7. **Review & merge:** job queue, flow, GitHub CI sweep.
8. **Plan import, stats, system routes**, if not already landed with phase 3.
9. **Packaging and switch-over tooling:** release workflow (cargo-dist or plain
   matrix builds), install script, `service install`, contract-fixture
   comparison, `docs/SWITCH.md`.

**How the work is organized (approved by the human on 2026-12-08):**
- **This card (T-325)** delivers this spec, the plan, the new repo (after the
  human confirms name, owner, visibility and license) and phase 1. Phase 1 is
  pushed from a fresh clone, because this worker's worktree belongs to the old
  repo.
- **Phases 2 to 9** become cards on a new board project `kanbot` whose path is the
  new repo's checkout. That needs the new repo registered in super.engineering,
  which the human does or asks for explicitly.
  - The cards are created in Backlog, with blockers in phase order, and the human
    approves them.
  - Phase 2 freezes the shared interfaces: the store API and the `Cmd` trait.
  - Phases 3, 5, 6 and 7 can then run in parallel within the project's worker
    cap.
  - Each PR is reviewed and merged through the board as usual.

## Switch-over (the last step, with the human)

1. Install `kanbot`, and run the parity check on a copy of the live database:
   every read route and MCP tool compared to the Python board, plus the memory
   targets above.
2. Turn **Run the autopilot** off on the Python board, and close the `kanban-main`
   tab, so nothing writes the JSON slot files after the import. Back up
   `tasks.db` (SQLite backup API).
3. Stop the Python launchd job, `kanbot service install` with the human's env,
   and start it. The first start imports the slot files.
4. `kanbot connect --all --user-config --apply`. Open Claude sessions pick up the
   new MCP command on their next start; old `python -m kanban_mcp` processes keep
   working against the same database until then.
5. **Rollback** if needed: stop `kanbot`, start the Python job. v14 is additive.
   Known limits, documented and accepted, with no shim:
   - workers started by `kanbot` meanwhile are missing from the Python slot
     files, so release them by hand
   - a pause set in `kanbot` is not seen by Python

The switch is done by the human, or by the worker with the human's go-ahead on
the card at that time.

## Left to the builder

- Exact crate versions and minor crate choices; pool sizes.
- The `se worktree create --json` answer shape (check the real tool).
- Module boundaries inside each folder, as long as files stay small.
- Whether phase 8 folds into earlier phases.
- Wording of new comments and log lines, in the style of the existing ones.

## Calls made by the worker (for the human to check)

- **Name:** Kanbot (confirmed). The crate and binary are lowercase `kanbot`, as
  cargo requires; the name is free on crates.io.
- **Identity:** env vars with no public default, instead of hardcoded Gekkotron.
- **Dead workers:** blocked after 15 minutes gone.
- **Problem projects:** shown in the UI, not commented on cards.
- **Git source:** dropped, along with the two one-off maintenance repairs.
- **OpenAPI:** generated, not hand-kept.
- **Workers table:** one row per worker start, so stats count restarts.
- **Public docs:** the new repo gets public docs written from this spec; the spec
  itself stays here.
- **Rollback:** its limits are documented rather than shimmed.
- **Install:** release binaries + install script + `cargo install`. A Homebrew tap
  needs a second public repo and is left out unless the human wants it.

## Appendices

- A: `2026-12-08-rust-rewrite-appendix-a-autopilot-review.md`: autopilot, review,
  agents, live and stats behavior, with exact commands, constants and texts.
- B: `2026-12-08-rust-rewrite-appendix-b-store-api-mcp-ui.md`: store, REST, MCP
  and browser behavior.

Where an appendix describes a feature this design cuts, the cut wins.
