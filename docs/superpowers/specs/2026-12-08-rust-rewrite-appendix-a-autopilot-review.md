# Behavior inventory: autopilot, review, agents/live/stats (Python -> Rust)

Paths relative to repo root. "board" = this FastAPI server; "se" = super.engineering CLI; "gh" = GitHub CLI.

## 0. Quick map and dead/redundant summary

- Server lifespan starts `AutopilotRunner(store).run()` (main.py ~L166): three asyncio loops = hourly tick, 60 s sync, 60 s review sweep.
- Tick = wake LLM `kanban-main` via `se`. Sync = per-card status push + question relay + slot release + worktree cleanup (deterministic, KEEP).
- Slots CLI (`scripts/kanban` -> `python -m kanban_ui.autopilot` -> `slots.main`) is used only by the LLM main agent. A Rust dispatcher replaces it with in-process functions but MUST keep the on-disk slot files (sync, cleanup, agents, stats all read them).
- DEAD / ONLY-FOR-LLM-MAIN (drop in Rust):
  - `tick.py` entirely: `_decide`, `TickSe`, `_fresh` (/clear every N ticks), `CLEAR_WAIT_MS`, `abandon`, osascript notify of "Press Enter", `main-agent-notes.md`, `_main` state, `last_main()`.
  - `config.LABEL="kanban-main"`, `FRESH_EVERY=6`, `fresh_every()`, env `KANBAN_MAIN_FRESH_EVERY`.
  - `brief/first-message.md`, `save-notes-message.md`, `tick-message.md`; `MAIN_AGENT.md` everything EXCEPT the "Worker brief" block (that is the template to keep).
  - `slots.py`: `KANBAN_LEGACY=1` path ("per-project main agents are retired", claim returns exit 3); entries without `owner: kanban-main` ("retired per-project main agents"); `queue`/`projects`/`status` text printers; `__main__.py`; `scripts/kanban`.
  - `/api/autopilot/tick` ("Tick now") and `status.main`/`status.tick` fields only describe the LLM tick; `agents.py::_main` and `_fresh_state` exist to render kanban-main's state.
  - Duplication: `ci_state` exists twice with different inputs (sync.py uses `gh pr view statusCheckRollup`; review/core.py uses `gh pr checks` buckets). `_pr_url` duplicated in sync.py, cleanup.py (`_pr_url`), review/__init__.py (`pr_url_for`), review/runner.py (`_pr_url`) with different priority orders. `gh_user()` duplicated (autopilot.config, review.adapters). `FINISHED` map in slots vs `_FINISHED` in agents vs `_OVER`/`_FINISH` in stats.
  - `rules.py::_apply_simple_action` etc. (generic rules.json engine) is unrelated; only `_submit_command`, `CommandRunner`, `rule_key`, `restore` matter for review.

## 1. Autopilot

### 1.1 Config (`autopilot/config.py`; read from env at call time)
- `KANBAN_AUTOPILOT_ROOT` (default: repo root = parent of kanban_ui package). `state_dir = <root>/kanban_data`.
- `KANBAN_SE_BIN` default `~/.super.engineering/bin/se` (expanduser).
- `KANBAN_GH_USER` default `Gekkotron`.
- `KANBAN_AUTOPILOT_EXCLUDE` comma list of board project ids to skip.
- `FALLBACK_TOTAL=4`, `FALLBACK_PER_PROJECT=2` (used when board unreachable by the CLI).
- Subprocess env: copy of os.environ with `PATH = "<dir of se bin>:/opt/homebrew/bin:/usr/bin:/bin"`.
- Board URL: `http://${KANBAN_HOST:-127.0.0.1}:${KANBAN_PORT:-7777}`.
- Settings table keys (store `SETTINGS_KEYS`, ints stored as text, `PUT /api/settings`): `max_workers_total` (default 4), `max_workers_per_project` (default 2), `max_reviewers` (default env `KANBAN_REVIEW_MAX_CONCURRENT` clamped 1..20, junk->1), `autopilot_enabled` (0/1). Per-project: `projects.max_workers` (nullable int override), `projects.priority` (high|normal|low; anything else = normal), `projects.auto_merge` (0/1), `projects.path`, `description`, `goal`.
- Turning `autopilot_enabled` off->on calls `runner.wake()` (tick soon) and publishes live `{"type":"autopilot"}`. Changing `max_reviewers` calls `apply_review_limit` (updates limit and drains queue).

### 1.2 Runner schedule (`autopilot/runner.py`)
- `tick_every=3600 s`, `sync_every=60 s`. Loop poll granularity 0.5 s.
- Tick and sync loops: while `autopilot_enabled` is false do nothing and reset `next_due=0` (first run is immediate on enable; tick loop also clears stale wake event). When enabled and due: tick is skipped (recorded `"skip: automation paused"`) if rules engine `paused`; otherwise run fn in a worker thread unless that kind is already running.
- Review sweep loop (`review.sweep_github_ci`): every 60 s regardless of `autopilot_enabled` (Auto-merge is a per-project opt-in; the sweep itself honors rules `paused`).
- Status per kind: `{last_at (UTC iso secs), last_result, last_error, running}`. Error classification of a result string: starts `error:`, or starts `skip:` and contains `not reachable`, or starts `open failed`/`send failed`, or contains `fresh start failed`. Each record publishes live `{"type":"autopilot"}`.
- `GET /api/autopilot/status` -> `{enabled, tick{..}, sync{..}, main{state,at}}` (503 if runner missing). `POST /api/autopilot/tick` -> `{"result": str}`; 409-ish via AutopilotBusy / AutopilotOff.
- Rust: keep sync loop and review sweep as is; replace tick loop with the dispatcher (section 1.8).

### 1.3 Sync pass (`sync.run_sync`, every 60 s while enabled)
Order:
1. Preflight (else return `"skip: board or super.engineering not reachable (...)"`): `GET {board}/api/projects` (5 s timeout) and `se agents list --worktree <root> --output json` must return a JSON object (any JSON, even an error, passes).
2. `run_once`: for every tracked card -> `_process`.
3. `slots.release_finished(board.task, state_dir)`.
4. `cleanup.cleanup_released(board, state_dir, gh)` (failures logged, appended to message, never fatal).
5. Result string: `"synced N card(s)"` + `"; released T-1 (done), ..."` + `"; worktrees T-1 (deleted), ..."`.

Tracked cards: every `kanban_data/*-main-agent-state.json` entry that is a dict with truthy `worktree` (any state, running or released; id->(file,entry)).

Per card `_process` (all `se` calls have `--output json`, 20 s timeout; the board HTTP timeout 20 s; board writes send header `X-Kanban-Actor: agent:kanban-sync`):
1. `GET /api/tasks/{id}?history_limit=0`. closed = status in {done, cancelled} or `archived_at` set.
   - closed and memo.pushed empty: skip card untouched.
   - closed and memo.pushed set: plan = delete status (`DELETE /api/tasks/{id}/agent-status`, 404 ignored) and reset memo to empty.
2. Find worker: `se agents list --worktree <entry.worktree> --output json` -> `response.agents[]`. Exit nonzero with `error.code=="not_found"` => no agent. Other failure => card skipped this pass (exception logged). Pick: if entry.`target` set, the agent whose `stable_target_id == target`; else if exactly one agent with `provider_key=="claude"` use it (restart recovery); with no target, first claude agent. If a different `stable_target_id` is found than stored: rewrite slot entry `target=<new>` (under slot lock, only if worktree and old target unchanged) and use it.
3. Last text: `se agent read --worktree <wt> --to id:<stable_target_id> --last 1 --output json` -> `response.targets[0].messages[-1].text`.
4. Worker state (`worker_state`): no agent -> `gone`; raw `state` map {working->working, idle->idle, review->idle}; unmapped: lowercase contains "approv" or "permission" -> `approval` else `unknown`; mapped idle AND last text contains a question -> `question`.
5. PR + CI: PR url = first valid (`^https://github\.com/[^/]+/[^/]+/pull/\d+$`) of: entry.`pr`; card.`links[]` with `type=="pr"`; else if entry.`branch`: `gh pr list --head <branch> --json url --limit 1` (cwd=worktree). If url: `gh pr view <url> --json number,state,statusCheckRollup` -> number, CI state. gh env: `GH_TOKEN` from `gh auth token --user <gh_user>` (cached per pass). On any gh error keep the last memo values for pr_url/pr_number/ci.
6. CI state derivation (`sync.ci_state`, from statusCheckRollup list): empty -> `none`; per check value = first non-empty of `conclusion`, `state`, `status`, uppercased; any in {FAILURE, ERROR, CANCELLED, TIMED_OUT} -> `failure`; all in {SUCCESS, SKIPPED, NEUTRAL} -> `success`; else `pending`.
7. If state == question: `GET /api/tasks/{id}/history?limit=100` -> `.items[]`.
8. Plan (pure `plan_card`), memo per card (see 1.5).
   - Status payload `PUT /api/tasks/{id}/agent-status`: `{"state","detail","worktree","pr_url","pr_number","ci"}`; `detail` = question capped to 2000 chars (`text[:1999]+"…"`) only when state==question, else null; `worktree` = basename of path. Put only if sha1(json sorted keys of payload) != memo.pushed OR no `pushed_at` OR age >= HEARTBEAT=120 s (heartbeat keeps board's NEEDS_ME staleness window of 300 s alive).
   - Question relay (below).
   - Local macOS notification (`osascript -e 'display notification "<msg>" with title "Kanban"'`) on state change into `question` ("<id>: worker asks a question") or `approval` ("<id>: worker needs approval"). Nice-to-have in Rust.
9. Execute in order, checkpointing memo after irreversible steps: PUT status; for each comment `POST /api/tasks/{id}/comment {"text"}` then persist q_key,q_at,relayed=[],delivered=false; if relay text: re-read agent and last text, re-verify state is still `question` with the same extracted question, then `se agent send --worktree <wt> --to id:<tid> --prompt <text> --output json` (not_found => false); success -> persist q_key,q_at,relayed,delivered and comment `"↪ sent to the worker"`; else comment `"not delivered: the worker is no longer waiting"`.

### 1.4 Worker question relay
- Marker: line starting with `QUESTION FOR HUMAN:` (case-sensitive, at line start). `extract_question(text)`: scan lines from the LAST to first; first (i.e. last in text) line starting with marker -> strip marker from that line, join from that line to end of text with `\n`, `.strip()`. None if absent/empty text.
- The worker brief instructs the worker to end its turn with that line (not use the interactive tool); the answer arrives as the next message.
- Episode key `q_key = sha1(last_text or question)`. New key => comment `"❓ Worker asks: {question}\n\nReply in a comment to answer."` and memo `q_at=now, relayed=[], delivered=false`.
- Answer detection (`relay_text`): history rows with `action=="comment"`, `actor=="user"` (exact string; agents/automation comments never count), `id` not in memo.relayed, `ts > q_at`; sorted by (ts,id); texts joined with `"\n\n"`. Sent once per episode (`delivered` latch) as `"Answer from the human (via the board) to your question: " + text`.
- Leaving question state resets q_key/q_at/delivered.
- Auto-label of states used by board: working|question|approval|idle|gone|unknown.

### 1.5 State files
- Slots: `kanban_data/<slug>-main-agent-state.json`, slug = `re.sub(r"[^a-z0-9]+","-", name.lower()).strip("-")`. JSON object keyed by card id:
```json
{"T-012": {"label":"T-012 Short title","worktree":"/abs/path","started":"2026-12-07T10:00:00Z",
  "state":"running|done|blocked|cancelled","owner":"kanban-main",
  "target":"<se stable_target_id>","branch":"...","pr":"https://github.com/o/r/pull/1",
  "ended":"UTC","released_by":"kanban-sync",
  "worktree_cleanup":"deleted|closed|failed|gone","cleanup_checked":"UTC"}}
```
  Timestamps format `%Y-%m-%dT%H:%M:%SZ`. Extra free-form keys can be set via `set k=v` (string values). Writes: temp file `<p>.tmp` + atomic rename, 2-space indent + trailing newline. Single global lock: exclusive `flock` on `kanban_data/.kanban-slot.lock` for every read-modify-write (claim, set, release, drop, release_finished, `_remember_target`, cleanup `_record`).
- Sync memo: `kanban_data/sync-state.json` `{card_id: {pushed(sha1), pushed_at(iso), q_key, q_at, relayed:[history ids], delivered:bool, last_state, pr_url, pr_number, ci}}`. Atomic write same way.
- Notes file `kanban_data/main-agent-notes.md`: LLM only, drop.
- Stats page reads slot files (`started`, `ended`, `state`), so keep `started`/`ended`.

### 1.6 Slot caps, priority, hold rule (`slots.py`)
- running = entries with `state=="running"`. Count total across all slot files and per slug.
- Caps: `GET /api/settings` (`max_workers_total`, `max_workers_per_project`) + `GET /api/projects` per-project `max_workers` (non-null) keyed by slugify(name); fallback 4/2 if board unreachable.
- Board projects considered: `GET /api/projects` -> `.projects[]`, not `archived`, id not in exclude set.
- Approved cards: `GET /api/board?project_id=<id>` -> `.tasks.approved[]` (fields `id,title,priority,moved_at`).
- Pick order: project priority (high=0, normal=1, low=2) then card priority (critical 0, high 1, normal 2, low 3; unknown=2) then `moved_at` ascending (oldest first, "" sorts first).
- `problem(repo)`: `"board project has no repo path"` if no path or not a dir; `"repo not registered in super.engineering"` if realpath(repo) not in se primary checkouts. Cards of problem projects are skipped.
- se projects: `se workspace list --json` -> recursively walk; every dict with `is_primary` true and `path` and `project_id` => map realpath(path)->project_id. (`se_project` is what `--project` gets.)
- Target branch: `git -C <repo> symbolic-ref --short refs/remotes/origin/HEAD`, take after first `/`; fallback `main`.
- Claim algorithm (under lock): if entry already running -> ok (idempotent). total >= total_cap -> refuse; project running >= project cap (`proj_caps.get(slug, default)`) -> refuse; HOLD RULE: `held = high-priority projects (slug) that have Approved cards, a valid repo path in se, and ZERO running workers`, excluding the case where the claiming slug is itself in that waiting list (then `held=[]`); if `total + len(held) >= total_cap` -> refuse ("held for high-priority project(s)"). Never stop running workers. Success writes `{"label": card, "started": now, "state":"running","owner":"kanban-main"}`. `high_candidates` is computed BEFORE the lock (board/se I/O), `held_slots` is pure under the lock.
- Release: `done|blocked|cancelled` sets `state`, `ended`. Drop deletes entry. `set` writes string fields.
- Auto-release (`release_finished`, sync step 3): for each running entry fetch card; `finished_state`: status `testing` -> `done` only if card has a link `type=="pr"` with value, else stays running; `blocked`->`blocked`; `uat`/`done`/`cancelled`->`done`. (Cards back in approved/backlog are NOT auto-released: LLM did that; in Rust the dispatcher should do `cancelled` itself.) Card fetch failure keeps the slot. Update sets `state, released_by:"kanban-sync", ended:now` after re-reading under lock.

### 1.7 Worktree cleanup (`cleanup.py`, runs each sync after release)
Pending entries: slot entries with `worktree` and `state != running` and (`worktree_cleanup` missing, OR in {closed, failed} and `cleanup_checked` missing/older than RECHECK=3600 s).
Per entry:
- `GET /api/tasks/{id}`; 404 => card None (deleted: result `failed` "card no longer on the board", no comment); other error => skip, no stamp.
- Card not final (final = done, blocked, cancelled) or (seen==closed and status != done): if seen is not None re-stamp `cleanup_checked` and continue; else (seen None) wait.
- Project path map from `GET /api/projects` (id->path). `se workspace list --json` once per pass (60 s timeout); walk for dicts with `id`, `project_id`, `path`; se failure => result `failed` with message.
- Item match: project ids whose `is_primary` item has realpath == project repo; the item in those projects whose realpath(path)==realpath(entry.worktree) (if worktree has a `/`) or `item.worktree == basename(worktree)`.
- Decision order: worktree equals repo or item.is_primary -> `failed` "primary worktree, left alone"; item missing: path absent on disk -> `gone` (no comment), else `failed` "worktree not found in super.engineering for this project".
- `decide`: card.status != done -> close ("card <status>"); not merged -> close ("PR not merged"); `local.uncommitted != 0 or local.unpushed != 0` (must both == 0) -> close ("uncommitted or unpushed work"); else delete.
- merged = `item.pr.state` lowercase == "merged", else `gh pr view <url> --json state` == MERGED (gh error => not merged). PR url: entry.pr, else card pr link (valid url only).
- Actions: delete = `se worktree delete <item.id> --json` (never --force); if refused fall through to `se worktree close <item.id> --json` -> `closed` (reason "delete refused (...)"); close failure -> `failed`. (`se` calls here use `--json`, 60 s timeout.)
- `seen == closed` re-check that again decides close: result closed, no se call. closed + failed result stays `closed`.
- Record `worktree_cleanup` + `cleanup_checked` (only if entry unchanged since read). If result equals previous, no comment. Comments (POST comment): `"worktree {name} deleted"`, `"worktree {name} closed, files kept on disk: {reason}"`, `"worktree {name} cleanup failed: {reason}. Clean it up by hand."` (none for gone / deleted-card).
- Result list reported in sync message.

### 1.8 What the (to-be-replaced) LLM does, and what the deterministic dispatcher must do
From `MAIN_AGENT.md` per tick (the only non-deterministic part is brief writing, which is a pure template):
1. `kanban projects` -> list problems (report once). 2. Reconcile running entries (the sync already does all but back-to-approved/backlog => `release cancelled`). 3. For each queue row in pick order: `claim` (exit 3 => skip rest of that project / stop at total cap); move card `approved -> analyst` via `POST /api/tasks/{id}/move {"to_status":"analyst","comment":"main agent: claimed, starting a worktree","expected_from":"approved"}` (failure => drop claim, skip); fetch card (`GET /api/tasks/{id}`: description, acceptance, attachments' `path`), `GET /api/projects` (description, goal); render brief; run
   `se worktree create --project <se_project> --from-file <brief-file> --label "<T-012> <short title>" --provider claude --background --json`
   On failure: move `analyst -> approved` with reason, drop claim. On success: `set worktree=<abs> label="<T-012> <short title>"` (worktree path from se JSON output; not specified in repo, builder must inspect `se worktree create --json`), comment worktree on card. Writes use header `X-Kanban-Actor: claude:kanban-main`.
4. Worker finished/waiting messages: no longer needed (sync handles questions/PR/CI/release). Factual-question answering (`se agent answer`) is LLM-only; in Rust all questions go to the card.
5. Dead worker: card to `blocked` with reason + release blocked (sync gives `state=gone`; no auto-block exists today).
6. Authorization: LLM needed explicit human ask; the Rust dispatcher is the server so n/a. Rules for workers: never merge, never force-push, never push to target, never docker/emulator.
7. Trigger: tick interval 3600 s today (plus wake on enable). The dispatcher can run every sync pass or on Approved-move events; cap logic above unchanged.

Brief template (worker brief, fill `<...>`): keep verbatim from `kanban_ui/autopilot/brief/MAIN_AGENT.md` section "Worker brief". Placeholders: `<T-012>`, `<Project name>`, `<board URL>`, `<board_id>`, project goal line (only if goal non-empty), `<title>`, `<priority>`, `<description>`, `<acceptance or "none given: define it in your plan">`, Images line (only if attachments, one `path` per line), `<target>` (repo target branch). Note hardcoded: worker commits as Gekkotron identity (`60887050+Gekkotron@users.noreply.github.com`), co-author line "Claude Opus 5.5", `GH_TOKEN=$(gh auth token --user Gekkotron)`, worker sends `X-Kanban-Actor: claude:<T-012>`, moves analyst->in_progress, links PR, moves in_progress->testing, blocks on failure, ends turn with `QUESTION FOR HUMAN:` when needing a human.

## 2. Review and merge

### 2.1 Entry points and triggers
- Manual: `POST /api/tasks/{id}/review` -> 404 if no card; 409 + reason if `review_refusal`; else `submit_review(mode="button")`. Response `{"ok":true,"result":str,"queued":{rule,position,...}|null}`; if queued: result text `"Review queued: waiting for a free reviewer slot (N ahead of it)"` or `"(next in line)"`.
- `review_refusal(task)`: archived -> "card is archived"; status != testing -> "card must be in testing (is X)"; no PR (agent status pr_url, else first link type pr) -> "card has no PR (agent status or pr link)"; review already running or queued for the card -> "a review is already queued or running for this card".
- Auto (`maybe_auto_review(store, task_id, github_ci=None)`), never raises, runs on event loop, submits mode `auto` when ALL: task exists, status testing, not archived; project.`auto_merge` true; rules engine not paused; PR url known; (worker agent status `ci=="success"` OR `github_ci == (url,"success")`); `review_refusal` is None; no `rule_firings` row for (rule_key `builtin:review-auto`, task, anchor=task.`moved_at`) (once per stay in Testing; moved_at has 1 s resolution). After submit it writes `record_rule_firing("builtin:review-auto", task_id, moved_at)`.
- Callers of `maybe_auto_review`: event feed on `task_moved` to testing and `task_created` into testing (events.py, skipped if actor is "quiet"); `PUT /api/tasks/{id}/agent-status` (after every push); project update when `auto_merge` goes false->true (for every Testing card of project); `POST /api/tasks/{id}/links` with `type=="pr"` on a Testing card (if it returns None then `check_github_soon` = background sweep for that card).
- GitHub sweep `sweep_github_ci(store, only=None)` every 60 s (+`check_github_soon`): candidates = (rules not paused) for each project with auto_merge, each Testing card (optionally only one id) whose agent status ci != success, `review_refusal` None, no rule_firing for current moved_at. `github_ci_states(urls)` in a thread: `core.ci_state(gh.checks(url))`, per-url failure => `none` (fail closed; no gh client => all `none`). Then `maybe_auto_review(..., github_ci=(url, state))` per card.
- rules.py has no builtin triggers in rules.json; "builtin:review" and "builtin:review-auto" are just keys: `REVIEW_KEY="builtin:review"` is the CommandRunner rule key (manual rule, `{"id":"builtin:review","name":"review","trigger":{"type":"manual"},"action":{...}}`); `AUTO_KEY="builtin:review-auto"` only keys the `rule_firings` dedupe. `CommandRunner.restore` always appends `review_rule(store)` to loaded rules so persisted review jobs survive restarts.
- Review rule action: `cmd=<python>`, `args=["-m","kanban_ui.review","{task_id}","{mode}"]`, `env={"KANBAN_URL": board_url}`, `log_file=<log dir>/review.log` (`KANBAN_LOG_DIR` or `<rules_file dir>/logs`, name slug of rule name), `max_concurrent=settings.max_reviewers`, `max_runs=REVIEW_MAX_RUNS=3`. In Rust the review "job" can be an in-process task; behavior to keep: one per card, FIFO queue, concurrency cap = max_reviewers, restart-survival.

### 2.2 CommandRunner semantics (shared engine; review is its main user)
- Key `(rule_key, task_id)`. Submit: already running -> "already running"; already queued -> "already queued"; `max_runs` check via `command_runs.runs >= max_runs` -> move card to `blocked` actor `automation` with comment `"'review' already ran N times for this task (max_runs=3); not launching again. Move the card out of Blocked to allow new runs."`. Else queue (+persist) if stopping, rules paused, or running count for key >= max_concurrent; else start.
- Start: `bump_command_runs(+1)` (INSERT runs, last_started_at); spawn in own session (survives server restart), stdin devnull, stdout+stderr appended to log file, env = server env + LANG fallback `en_US.UTF-8` + rule env. Persist `command_jobs` row state=running with pid and `proc_start` (`ps -o lstart=`).
- Finish: exit code 75 (EX_TEMPFAIL) or spawn failure => `runs -= 1` (not counted); store `last_rc`; delete job row; keep last 20 in `history`; drain queue; publish live `{"type":"jobs","id":task_id}`. Nonzero rc is pushed to engine `last_errors`.
- Restart (`restore`): running rows re-attached only if pid alive AND proc_start matches (else row deleted); watcher polls `os.kill(pid,0)` every 2 s. Queued rows resubmitted in order (rule must still exist; card deleted/archived => row dropped; orphaned rules older than 7 days dropped when rules.json loaded OK).
- `command_runs` reset (DELETE rows for task) when a card moves out of `blocked` by a non-machine actor.
- Tables: `command_runs(rule_key, task_id, runs, last_started_at, last_rc, PK(rule_key,task_id))`; `command_jobs(rule_key, task_id, state queued|running, rule_name, ctx JSON, pid, proc_start, queued_at, started_at, PK(rule_key,task_id))`; `rule_firings(rule_key, task_id, anchor, fired_at, PK(rule_key,task_id,anchor))` (used by review-auto with anchor=moved_at; the general polling rules use it too). All cascade on task delete.
- `GET /api/agents` includes `commands.running/queued` from `rules_status()["commands"]` (`{running:[{rule,task_id,pid,started_at}], queued:[{rule,task_id,queued_at}], orphaned, finished}`).

### 2.3 Runner steps (`review/runner.py`, argv `<task_id> <button|auto>`)
Constants: `POLL_SEC=30`, `CI_DEADLINE_SEC=1800`, `RERUN_GRACE_SEC=120`, `RUN_DEADLINE_SEC=7200`, `MAX_FIX_ROUNDS=2`, `STALE_POLLS=6`, `PUSH_OUTPUT_CHARS=1500`, `CLAUDE_TIMEOUT_SEC=1800`, `DEPS_TIMEOUT_SEC=900`. Exit codes: 0 normal/handled, 75 retry-later (not counted as a run), 1 crash/usage. Run dir: `$KANBAN_RUNS_DIR` or `~/Library/Logs/agent-kanban/runs` + `/<task_id>/review-<UTC yyyymmddThhmmssZ>/` (holds `runner.log`, `review-N.json/.log`, `fix-N.json/.log`, `wt/`).
Board client: base `$KANBAN_URL` (default http://localhost:7777), header `X-Kanban-Actor: agent:review`, timeout 20 s. `move` returns False on 4xx (card moved), raises otherwise; `comment` swallows errors.
GH client: token from `gh auth token -u <gh_user>` (fail => "no gh token for X"; on `__main__` failure comments `review: could not start: <e>` and exits 1); all gh calls with `GH_TOKEN`.

start():
1. `method = $KANBAN_MERGE_METHOD` (valid: merge|squash; "rebase" never).
2. Fetch card; if not testing/archived -> comment `review: card is <status>[ (archived)], not Testing`, exit 0. PR url = `card.agent.pr_url` else first `links[type=pr]`; none -> `review: card has no PR`, exit 0.
3. URL must match `https://github.com/<owner>/<repo>/pull/<n>` and owner (case-insens.) == gh_user, else comment `review: refused, <repo> is not owned by <user>`, exit 0.
4. mode auto and project.auto_merge off -> comment `review: auto-merge was turned off, not merging`, exit 0.
5. `_fresh_pr`: `gh pr view <url> --json number,state,isDraft,headRefName,headRefOid,baseRefName,mergeable,url,files,changedFiles`. MERGED -> move Testing->Done with comment `✅ PR #N was already merged` (comment only if move refused), exit 0. Not OPEN -> Block `review: PR #N was closed without merging`. Draft -> comment `review: PR #N is a draft, nothing to do`, exit 0.
6. Project path required (else Block `review: project has no local path`); invalid method env -> Block. `_pick_method`: `gh api repos/<owner>/<repo>` flags `allow_merge_commit`/`allow_squash_merge`; preference order `[preferred] + [merge, squash]`; if no flags present, assume both; if none allowed -> Block `review: the repository allows only rebase merges, and the review never rebases`; API error -> preferred or `merge`.
7. Checkout: `git -C <repo> fetch origin +refs/heads/<head>:refs/remotes/origin/<head>`; `git -C <repo> worktree add --detach <run_dir>/wt origin/<head>`. Failure -> Block `review: could not check out the PR branch: ...`. Git env: identity `GIT_AUTHOR/COMMITTER_NAME|EMAIL` from `KANBAN_GIT_NAME` (Gekkotron) / `KANBAN_GIT_EMAIL` (60887050+Gekkotron@users.noreply.github.com); PATH appended with `~/.local/bin:/opt/homebrew/bin:/usr/local/bin`.
8. Always at end: `git -C <repo> worktree remove --force <wt>` + `worktree prune`.

loop() (each iteration checks 2 h deadline -> Block `review: run exceeded 2 h`; card still Testing and not archived else comment `review: card left Testing, stopping` exit 0; fresh PR):
1. If `mergeable=="CONFLICTING"` and PR head != local HEAD: `_settle_pr` (poll up to 6x30 s until heads match, else re-sync checkout and restart iteration).
2. If still CONFLICTING: fix round with brief `This PR conflicts with <base>. Resolve the merge conflicts: merge origin/<base> into this checkout (git fetch origin <base>; a merge commit, never a rebase) and resolve them.`
3. `_wait_ci`: loop {2 h check; fresh PR; local sha = `git rev-parse HEAD`; if PR `headRefOid` != sha: `git fetch` + `git checkout --detach origin/<head>`, state pending; else `gh pr checks <url> --json name,state,bucket` (read stdout even on nonzero exit; "no checks reported" => []; other failure raises), `core.ci_state`; once any checks seen, a later empty list counts as pending}. On `failure`: first time per sha -> `gh run list -R <o/r> --branch <head> --json databaseId,conclusion,headSha` and `gh run rerun <id> --failed -R <o/r>` for runs with `headSha==PR head` and conclusion in {failure,cancelled,timed_out}; then wait up to RERUN_GRACE_SEC=120 s polling every 30 s; still failing => return failure. `success` or `none` returns. Pending past 30 min -> comment `review: CI still pending after 30 min, click Review & merge to retry`, exit 75.
   - CI green = `core.ci_state`: [] -> `none`; any bucket in {fail, cancel} -> `failure`; all buckets subset of {pass, skipping} -> `success`; else `pending` (fail closed).
4. Failure: fix round with brief `CI is failing on this PR. Fix the failures below.\n\n<Failing checks: names (buckets fail/cancel)\n<gh run view <id> --log-failed -R <o/r> last 1500 chars each>>` (text capped 3000).
5. Review: `reviewed = HEAD sha`; `reviews += 1`; run claude (2.4); usage-limit detect; `parse_verdict`; unparsable -> Block `review: could not read the review verdict: <err>`. Comment `findings_comment(n, findings)`: `🔍 review round N: clean` or `🔍 review round N:` + lines `[important|nit] file[:line] — summary`.
6. `important` findings -> fix round `Fix these blocking review findings on this PR:\n<[sev] file:line — summary lines>`. Nits never block. Else `_merge`.

_fix_round(brief): `rounds >= 2` -> Block `review: still not clean after 2 fix rounds:\n<remaining>`; rounds++; deps install (2.5); old=HEAD; run claude fix; usage-limit check; if HEAD unchanged -> Block `review: fix round N produced no commit`; claude rc!=0 or is_error -> Block `review: fix round N failed: <result[:300]>`; card still testing check; deps again; `git -C <wt> push origin HEAD:<head>`. OK -> comment `🔧 fix round N:` + commit subjects (`git log --first-parent --format=%s <old>..HEAD`). Push failure: only a line matching `^\s*! \[rejected\]` counts as a race: first time comment `review: push rejected (someone pushed meanwhile); re-checking` + refresh checkout; second -> Block `review: push rejected twice: <tail 1500>`; non-race -> Block `review: push failed: <tail>`. Note rounds count includes conflict, CI and review fixes together (max 2 total).
_merge(reviewed, method): fresh PR; if head != reviewed -> `_head_moved` (first time refresh checkout and loop; second -> Block `review: PR head kept moving while merging, not merging`). Re-read checks: need `success`, or (`none` AND mode != auto AND no checks ever seen in this run); else head_moved path with `review: CI is no longer green (<state>) after the review`. In auto mode: sensitive-file gate (2.6); if hits OR `changedFiles - len(files) > 0` -> comment `🛡 reviewed and green, but it touches <files joined ", " | "N+ files" | "more files than GitHub lists (N changed)"[ and K more files not listed]>: needs your merge (click Review & merge)`, finish with NO merge (card stays Testing). Auto and project.auto_merge now off -> comment `review: auto-merge was turned off, not merging`. Card not Testing -> comment `review: card left Testing, not merging`. Merge: `gh pr merge <url> --<merge|squash> --match-head-commit <reviewed sha>`; failure text matching `head branch was modified|head commit` (case-insens.) => head_moved path, else Block `review: merge refused: <text[:400]>`. Success: `POST /api/tasks/{id}/move {"to_status":"done","comment":"✅ merged #N at <sha7>","expected_from":"testing"}`; if move refused: plain comment; on move error comment `<msg> (could not move the card: e)`. (Stats counts `✅ merged #%` comments.)
Block(reason): `POST move {"to_status":"blocked","comment":reason,"expected_from":"testing"}`; if refused, plain comment. Other terminal handlers: ClaudeUnavailable -> Block `review: <e>`; ClaudeTimeout -> Block `review: claude timed out`; unexpected exception -> comment `review: runner crashed: <e>`, exit 1.

### 2.4 Claude invocations (headless, cwd = checkout)
- Binary resolution: `$CLAUDE_BIN`, else `~/.local/bin/claude` if executable, else `which claude`, else newest `~/Library/Application Support/Claude/claude-code/*/claude.app/Contents/MacOS/claude`; none => ClaudeUnavailable("claude CLI not found"). Optional `--model $KANBAN_REVIEW_MODEL`. stdin devnull, own session, timeout 1800 s (SIGTERM, wait 15 s, SIGKILL -> ClaudeTimeout). stdout parsed as one JSON object (`is_error`, `result`, `structured_output`); non-JSON => `{is_error:true,result:<last 300 chars>}`. Env: gh token env + PATH prefixed with tool dirs + git identity.
- Review: `claude -p <review_prompt> --output-format json --json-schema <VERDICT_SCHEMA json> --permission-mode dontAsk --allowedTools Bash Read Grep Glob --disallowedTools "Bash(git push:*)" "Bash(gh pr merge:*)" "Bash(git rebase:*)"`. Prompt: `Review pull request <url> for correctness bugs before it is merged. The PR head is checked out in the current directory; read the diff with \`gh pr diff <n>\` and read the surrounding code as needed. Look for real defects: logic errors, broken edge cases, crashes, races, data loss, security problems, and violations of the repo's CLAUDE.md rules. Verify each finding against the code before reporting it. Report every finding in the structured output: severity 'important' for a bug that must be fixed before merge, 'nit' for anything else (style, minor cleanups). An empty findings list means the PR is clean. Do not edit any file and do not post anything to GitHub.`
- VERDICT_SCHEMA: `{"type":"object","required":["findings"],"properties":{"findings":{"type":"array","items":{"type":"object","required":["severity","file","summary"],"properties":{"severity":{"enum":["important","nit"]},"file":{"type":"string"},"line":{"type":["integer","null"]},"summary":{"type":"string"}}}}}}`. `parse_verdict`: `is_error` -> fail with `result[:300]` (or "no structured_output"); `structured_output.findings` must be a list and every item valid (strict; any bad item fails the whole verdict); bool is not a line number.
- Fix: `claude -p "<findings_text>\n\nFix only these. Run the repo's checks; its dependencies are already installed when it has a lockfile, so install nothing else. CI after the push is the real verification. Commit your changes (git commit; the author identity is already set) with a message ending with the line \`Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>\`. Do not push, do not merge, do not rebase, do not post to GitHub." --output-format json --permission-mode dontAsk --allowedTools Bash Read Edit Write Grep Glob --disallowedTools <same 3 denied>`.
- Usage limit (`is_usage_limit`): if rc != 0 or is_error, and `result + stderr(last 2000)` matches (case-insens.) `usage limit reached|hit your [a-z0-9 -]*limit|limit will reset|\brate[ _]limit(ed)?[ _](error|exceeded)\b|\btoo many requests\b|\boverloaded_error\b` -> comment `review: Claude usage limit reached, click Review & merge to retry`, exit 75.

### 2.5 Dependency install (before every fix-round claude call and before push)
Only if `package.json` exists at checkout root; first lockfile present wins: `pnpm-lock.yaml` -> `pnpm install --frozen-lockfile`; `yarn.lock` -> `yarn install --frozen-lockfile` (or `yarn install --immutable` if `.yarnrc.yml` exists); `bun.lock`/`bun.lockb` -> `bun install --frozen-lockfile`; `package-lock.json`/`npm-shrinkwrap.json` -> `npm ci`. Skipped if sha256 over (package.json + lockfiles) name+bytes equals last install digest for this checkout (a failed install is not retried unchanged). Failure only comments `review: could not install dependencies, the push may fail: <tail 600>`.

### 2.6 Auto-merge blockers (sensitive files; only in mode `auto`)
`SENSITIVE_PATTERNS = ["**/migrations/**", "*migration*", ".github/**", "*.lock", "package-lock.json", "pnpm-lock.yaml", "uv.lock", "Cargo.lock", "Podfile.lock", "gradle/libs.versions.toml", ".env*", "*secret*", "*.pem", "*.key"]`
Glob-to-regex: `**/` -> `(?:.*/)?`; `**` -> `.*`; `*` -> `.*` (crosses `/`!); `?` -> `.`; others escaped; anchored full-match. A path is sensitive if the regex matches the full path OR its basename. Case-sensitive. Note `*migration*` and `*secret*` match anywhere in path/basename. Also blocks when the PR lists fewer files than `changedFiles` (GitHub truncates at 100). Button mode (human click) never applies the gate and may merge when no CI checks exist (`none` ok only if no checks ever seen).

### 2.7 Card moves and comments summary (actor `agent:review`)
- Moves: testing->done (merge or already-merged), testing->blocked (any Block). Comments: listed above verbatim; plus `automation` actor move to blocked on max_runs.
- Review never touches Approved/in_progress; mode `auto` never overrides a human's Blocked.

## 3. agents.py, live.py, stats.py

### 3.1 agents.py: `GET /api/agents`
Read-only, no subprocess. Reads slot files (`kanban_data/<slug(project.name)>-main-agent-state.json`; entries that are dicts), store, runner status, `rules_status()["commands"]`.
- `running_slots(store, projects, known)`: task id -> `{project_id,title,label,branch,worktree(basename),started}` for running entries whose card exists in THAT project and status not in {done, uat, cancelled}.
- `all_slot_entries(projects, card_projects)`: `[(project_id, task_id, entry)]` for every entry (any state) whose card belongs to that project (used by stats).
- Response: `{"main": {label:"kanban-main", enabled, state, state_at, tick:{last_at,last_result,last_error}}, "workers":[{project_id,project_name,task_id,title,label,branch,worktree,started,agent:(task_agent_status dict|null),stale:bool}], "jobs":[{project_id,task_id,title,rule,status:running|queued,started_at,position}], "counts":{workers,workers_by_project,jobs_running,jobs_queued,needs_me}}`.
  - `stale` = agent status `updated_at` older than NEEDS_ME_STALE_SECONDS=300. `needs_me` = agent state in {question, approval} and not stale. Workers sorted needs-me first, then `started`.
  - `main.state` is None when autopilot disabled, or when `main.at` < tick `last_at` - 30 s. Paths in tick text reduced to basename (regex `(?<![^\s'"(\[=])/[^\s'"]+`) because exposed over MCP. DROP `main` in Rust (no LLM) or keep a stub `{label,enabled}`.
- `task_agent_status` table: `task_id PK, state (working|question|approval|idle|gone|unknown), detail, worktree, pr_url, pr_number, ci (none|pending|success|failure), source, updated_at`. Written by `PUT /api/tasks/{id}/agent-status` (ephemeral: no history row, no event; then publish live `agent` and `maybe_auto_review`); delete via `DELETE`. Per-project `needs_me` counts (state question/approval, card not archived, updated_at within 300 s) feed project list.
- `GET /api/tasks/{id}` adds `worker` (from running_slots). Board endpoint also attaches `agent` + `worker` per card.

### 3.2 live.py: `GET /ws` WebSocket
- Push-only, no data in messages; clients reload via REST. First message `{"type":"hello"}`. Inbound ignored. Per-client queue max 200 (`QUEUE_MAX`); overflow drops the client; each send timeout 2 s (`SEND_TIMEOUT`). `publish(msg)` thread-safe, never raises, no-op without a bound loop.
- Origin check: no Origin ok; Origin host == request Host ok; else must be in comma list `KANBAN_CORS_ORIGINS`; otherwise close code 1008.
- Message types seen: `{"type":"autopilot"}`, `{"type":"jobs","id":task_id}`, `{"type":"agent","id":task_id}`, `{"type":"task","id","project_id","action"}`, `{"type":"project","id"}`.

### 3.3 stats.py: `GET /api/stats?project=<id>&tz=<IANA>` (404 unknown project; bad tz -> UTC)
- Inputs: `store.stats_rows()` = `moves` (task_id, project_id, ts, to_status of every history action 'move' by id), `merged` (history rows action in comment|move with comment LIKE '✅ merged #%'), `pr_cards` (distinct task ids with link type 'pr'), `moved_at`, `projects` (task->project); slot entries from `all_slot_entries(all projects incl archived)`.
- Metrics (keys in order): `cards_done` (distinct cards with a move to done, exact), `workers_started` (slot entries with parseable `started`, exact), `agent_hours` (sum of intervals, 1 decimal), `prs_opened` (cards with PR link dated at first move to testing; inexact), `prs_merged` (cards with merged comment, exact; cards with PR that reached Done without the comment count at their first done time, inexact).
- Interval rules: slot `running` and card not finished (finished = last move in {uat, done, blocked, cancelled}, or testing with a PR link) -> (start, now), counts in `running`; else `ended` if present (exact); else end = first later move in {testing, uat, done, blocked, cancelled}, else card `moved_at` if > start else zero length; inexact.
- Periods `today` (local midnight of tz), `7d`, `30d` (rolling from now), `all`; `daily` last 30 local days (`DAYS=30`) with plain values per metric; `projects` per-project table (non-archived; empty when filtered) with totals per period. A count in a range is exact only if all contributing times are exact; agent_hours also becomes inexact when a worker with unknown end started in range. Each metric `{value, exact, note}` (two note texts: exact/estimate).
- Response: `{generated_at, tz, project, periods:[today,7d,30d,all], metrics:[{key,label,unit}], totals:{period:{metric:{value,exact,note}}}, projects:[{id,name,totals}], daily:[{date,<metric>:value...}], running}`. Labels: Cards finished/count, Workers started/count, Agent hours/hours, PRs opened/count, PRs merged/count.
- Dependence note: stats rely on slot file `started`/`ended` and the exact `✅ merged #N` comment text; Rust must keep both (or move to a DB table).

## 4. External command cheat sheet (exact)
- `se agents list --worktree <path> --output json` -> `response.agents[]` fields: `label`, `state`, `phase`, `provider_key` ("claude"), `stable_target_id`. Error: nonzero + stdout JSON `error{code,message}`; `code=="not_found"` = no workspace.
- `se agent read --worktree <wt> --to id:<id> --last 1 --output json` -> `response.targets[0].messages[-1].text`.
- `se agent send --worktree <wt> --to id:<id> --prompt <text> --output json`.
- `se workspace list --json` (walk whole JSON): items with `id, project_id, path, is_primary, worktree, pr{state}, local{uncommitted, unpushed}`.
- `se worktree delete <id> --json`, `se worktree close <id> --json` (60 s timeout).
- `se worktree create --project <se_project_id> --from-file <brief.md> --label "<card> <title>" --provider claude --background --json` (new; was LLM-run).
- Tick-only (drop): `se agents list ... label==kanban-main`, `se layout run tabs --worktree <root> --standalone --provider claude --label kanban-main --prompt ... --output json`, `se agent send --to label:kanban-main`, `se agent wait ... --idle --timeout-ms 15000`, `se agent interrupt`.
- gh: `gh auth token --user <u>` (review uses `-u`); `gh pr view <url> --json number,state,statusCheckRollup`; `gh pr view <url> --json state`; `gh pr list --head <branch> --json url --limit 1`; `gh pr checks <url> --json name,state,bucket`; `gh run list/rerun/view --log-failed`; `gh api repos/<o/r>`; `gh pr merge <url> --merge|--squash --match-head-commit <sha>`; `gh pr diff <n>` (inside claude).
- git: `symbolic-ref --short refs/remotes/origin/HEAD`, `fetch origin +refs/heads/H:refs/remotes/origin/H`, `worktree add --detach`, `rev-parse HEAD`, `log --first-parent --format=%s A..HEAD`, `push origin HEAD:H`, `checkout --detach origin/H`, `worktree remove --force`, `worktree prune`.
- osascript notifications (best effort, macOS).
- Board REST used by autopilot/review: `GET /api/projects`, `/api/settings`, `/api/board?project_id=`, `/api/tasks/{id}?history_limit=0`, `/api/tasks/{id}/history?limit=100`; `PUT|DELETE /api/tasks/{id}/agent-status`; `POST /api/tasks/{id}/comment|move|links`. Move body `{to_status, comment, expected_from}` (optimistic, 4xx if card not in expected status).
