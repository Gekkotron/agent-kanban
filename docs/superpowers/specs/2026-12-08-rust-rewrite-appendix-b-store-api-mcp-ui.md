# Behavior inventory: store / API / MCP / UI (for Rust rewrite)

## 0. Scope notes
- Python modules not in the 5 areas but reachable from main.py routes: `kanban_ui/agents.py` (GET /api/agents), `stats.py` (GET /api/stats), `autopilot/*` (runner, slots, sync), `review/*`. They read slot files, `gh`, `se` CLI, subprocess. Out of scope here; the routes are listed in section 2 so the spec can decide keep/cut.
- Whole system is one SQLite file shared by the web server and N stdio MCP processes. WAL, `foreign_keys=ON`, busy timeout 15 s, autocommit with explicit `BEGIN IMMEDIATE` for writes. The Rust code must keep that (rusqlite `busy_timeout(15000)`, WAL).
- Timestamps: ISO8601 UTC, `datetime.now(utc).isoformat(timespec="seconds")`, i.e. `2026-12-08T10:11:12+00:00` (1 s resolution, `+00:00` suffix, not `Z`). String comparisons are used in SQL (`updated_at >= cutoff`), so keep this exact format.

## 1. kanban_store

### 1.1 Tables (final schema after v13)
`projects`: id TEXT PK (slug); name TEXT NN; color TEXT NN default '#F10D30'; icon TEXT NN default ''; sort_order INT NN 0; archived INT NN 0; path TEXT NULL; created_at TEXT NN; auto_merge INT NN 0 (v7); max_workers INT NULL (v8; NULL = default); description TEXT NN '' (v11); goal TEXT NN '' (v11); priority TEXT NN 'normal' (v12; high|normal|low). `high_priority` (v10) is dropped in v13 (the drop is skipped silently on SQLite < 3.35; the column may still exist and is ignored).

`tasks`: id TEXT PK; title NN; status NN default 'backlog'; priority NN 'normal'; size NN 'M'; assignee TEXT NULL; description NN ''; acceptance NN ''; external_blocker TEXT NULL; created_at NN; moved_at NN (last status change); column_order INT NN 0; project_id TEXT NN default 'default' (soft FK, no REFERENCES); archived_at TEXT NULL (v5).
Indexes: idx_tasks_status(status, column_order); idx_tasks_assignee(assignee); idx_tasks_project_status(project_id, status, column_order) (created by v2).

`task_links`(task_id FK CASCADE, type, value, PK(task_id,type,value)).
`task_attachments`(id TEXT PK random hex 16 chars = token_hex(8), task_id FK CASCADE, filename, mime, size INT, created_at, actor); index (task_id, created_at).
`task_history`(id INTEGER PK AUTOINCREMENT, task_id FK CASCADE, ts, actor, action, from_status, to_status, comment); index (task_id, ts).
`task_blockers`(task_id FK CASCADE, blocker_id FK CASCADE, PK both, CHECK task_id != blocker_id).
`project_sources`(project_id PK FK CASCADE, type 'plan_md'|'git', config TEXT JSON, last_sync_at NULL, created_at).
`rule_firings`(rule_key, task_id FK, anchor, fired_at, PK(rule_key,task_id,anchor)). Will be cut with the rules engine.
`command_runs`(rule_key, task_id FK, runs INT 0, last_started_at, last_rc, PK(rule_key,task_id)).
`command_jobs`(rule_key, task_id FK, state queued|running, rule_name, ctx JSON, pid, proc_start (`ps -o lstart=`), queued_at, started_at, PK(rule_key,task_id)). command_runs and command_jobs are still used by the review job (see 4.5).
`task_agent_status`(task_id PK FK CASCADE, state, detail, worktree, pr_url, pr_number INT, ci, source, updated_at). Ephemeral worker status; never written to history.
`settings`(key PK, value TEXT: ints as text). `meta`(key PK, value).

### 1.2 Version storage and migration chain
- Version lives in `meta` row key `schema_version` (TEXT int). `schema.sql` is executed on every open (all `CREATE ... IF NOT EXISTS`) and seeds `INSERT OR IGNORE meta('schema_version','4')` and `('next_id','1')`. Then `_migrate_v2..v13` run in order, each idempotent and each checking `PRAGMA table_info` before `ALTER`. Version bumps use `UPDATE meta SET value=N` only if current < N. snapshot() hardcodes "schema_version": 5 (stale; do not rely on it).
- v2: add tasks.project_id (default env KANBAN_DEFAULT_PROJECT_ID or 'default') if missing; create idx_tasks_project_status; seed a default project ONLY if `projects` is empty (id env KANBAN_DEFAULT_PROJECT_ID|default, name env _NAME|"Default", color env _COLOR|#F10D30, icon env _ICON | first letter uppercase, sort_order 0).
- v3: projects.path. v4: project_sources table (via schema.sql; version bump only). v5: tasks.archived_at (+ rule_firings/command_* from schema.sql). v6: task_agent_status (bump only). v7: projects.auto_merge. v8: projects.max_workers + settings table. v9: task_attachments (bump only). v10: formerly high_priority, now bump only.
- v11: projects.description, goal (TEXT NN ''). v12 (BEGIN IMMEDIATE; keyed on stored version < 12): add projects.priority, `UPDATE projects SET priority='high' WHERE high_priority != 0` if the old column exists, bump. v13 (BEGIN IMMEDIATE): drop projects.high_priority if present (ignore OperationalError), bump to 13.
- Rust: open the DB in place; run the same idempotent chain; a v13 DB is a no-op; never lower the version. Compatibility: the Python app may be run against the same file during transition, so do not add columns beyond v13 without a v14 bump.

### 1.3 Task id allocation
`meta.next_id` counter (TEXT int). `_next_id()`: read n (default 1 if missing), write n+1, return `f"T-{n:03d}"` (T-001 ... T-999, T-1000 widens). Called inside the create_task `BEGIN IMMEDIATE`. create_task also accepts an explicit `task_id` (used by tests; no REST path exposes it). The counter is global across projects.

### 1.4 Constants
- STATUSES (UI order): backlog, approved, analyst, in_progress, testing, uat, done, blocked, cancelled.
- status_meta (owner): backlog user; approved agent; analyst agent; in_progress agent; testing agent; uat user; done user; blocked any; cancelled user. Titles: Backlog, Approved, Analyst, "In progress", Testing, UAT, Done, Blocked, Cancelled. JSON: `{"id","title","owner"}`.
- Status normalization (`normalize_status`): trim, lower, `-` and space to `_`; accept canonical; aliases: todo→backlog; analysis/analytics→analyst; inprogress/wip/doing→in_progress; review/qa→testing; acceptance→uat; closed→done; canceled→cancelled; Russian aliases (бэклог, согласовано, аналитика, в_работе, тестирование, приёмка/приемка, закрыто, заблокировано, отменено); also retried with underscores removed (so "in progress"/"InProgress" work). Else ValueError `unknown status: {value!r}; valid: backlog, approved, ...`.
- PRIORITIES: critical, high, normal, low ("medium" → normal). SIZES: S, M, L, XL (case-insensitive, uppercased). Error texts `unknown priority: ...; valid: ...`.
- PROJECT_PRIORITIES: high, normal, low. LINK_TYPES: memory, file, pr, url, plan. RESOLVED_STATUSES: done, cancelled.
- AGENT_STATES: working, question, approval, idle, gone, unknown. AGENT_CI: none, pending, success, failure. AGENT_DETAIL_MAX 2000. NEEDS_ME_STALE_SECONDS 300.
- ATTACHMENT_MAX_BYTES 10 MiB; ATTACHMENT_MAX_PER_TASK 20.
- SETTINGS_KEYS and defaults: max_workers_total=4, max_workers_per_project=2, max_reviewers=env KANBAN_REVIEW_MAX_CONCURRENT (junk→1, clamped 1..20, default 1), autopilot_enabled=0. Stored as text ints; rows not in the table fall back to the defaults; update is upsert.
- MACHINE_ACTORS = {automation, claude, codex, plan-import, maintenance, inbox}; `is_machine_actor`: lowercase-trim in the set OR startswith `agent:`, `claude`, `codex`.

### 1.5 Transition rules (there are NO enforced transition rules in the store)
- Any status may be moved to any status by any actor. The only guards: (a) agent-side human-only statuses (section 3.3), (b) `expected_from` optimistic check, (c) `pull_task` precondition.
- `move_task(id, to, actor, comment, column_order, expected_from)` in BEGIN IMMEDIATE:
  - unknown id → KeyError (404). `expected_from` is normalized; mismatch → StatusConflict message `task {id} is in '{cur}', not '{exp}' — someone else moved it; re-read the card before acting` (409 REST; `{ok:false,error}` MCP). Nothing changes.
  - from == to: NOT a status change. If column_order given → `_place_in_column`; if comment → history row action=comment (from/to NULL). `moved_at` untouched, no move row.
  - else: `UPDATE status, moved_at=now`; if column_order is None → column_order = max(column_order of that project+status excluding self, -1)+1; else `_place_in_column`. Insert history action=move with from/to/comment. If from=='blocked' and the actor is not a machine actor → `DELETE FROM command_runs WHERE task_id` (resets max_runs budget).
  - Returns task with history_limit=0.
- `_place_in_column(task, project, status, index)`: select other tasks of same project+status with archived_at IS NULL ordered (column_order, id); clamp index to [0,len]; insert; renumber all 0..n-1. column_order is per (project, status). Drag-drop sends a target index.
- `pull_task(id, assignee='claude')`: BEGIN IMMEDIATE; assignee must be NULL or equal; status must be 'approved' (RuntimeError texts `task {id} already assigned to {x}` / `task {id} is in '{s}', not 'approved'`); sets status='analyst', assignee, moved_at, column_order=max in project's analyst+1; history action=move approved→analyst actor=assignee comment "pulled".
- create_task: normalizes status/priority/size; title strip, non-empty else "title must not be empty"; unknown project → ValueError `unknown project: {id} (known: a, b)`; column_order = last+1 per (project,status); assignee/external_blocker "" → NULL; links via normalize_links (accepts `link_type` alias; errors `links[i].type must be one of [...]` / `links[i].value must be a non-empty string`; INSERT OR IGNORE); history action=create to_status=status. created_at=moved_at=now. Note: archived tasks still count in the MAX(column_order) of create/move.
- assign_task: trim, ""→NULL; no-op if unchanged; history action=assign comment `assignee → {name|—}`.
- add_comment: empty/whitespace → ValueError "comment text must not be empty"; history action=comment, comment=text (not stripped).
- update_fields: only non-None fields; title stripped, "" → error; priority/size normalized; external_blocker stripped, "" → NULL; only changed columns written; one history row action=update, comment = "; ".join of `priority: old → new`, `size: old → new`, or bare field names (title, description, acceptance, external_blocker). No change → nothing written.
- archive_task(archived, actor, comment): sets archived_at=now / NULL, status unchanged; no-op if already in the state; history action=archive|unarchive with comment.
- set_blockers(id, ids, actor): dedupe, trimmed, drop empties; unknown task → KeyError; self → "cannot block itself"; unknown ids → `unknown blocker task(s): ...`; cycle (DFS through existing edges) → `blockers would create a cycle: A → B → A`; unchanged set → no write; else replace all and history action=update comment `blockers: T-1, T-2` or `blockers: —`. Returns list in the given order.
- add_link: validated; INSERT OR IGNORE; returns added bool (rowcount>0). No history row. Links sorted by (type,value) on read.
- Blocker effects on status: none enforced; blockers are informational (used by rules `blockers_done`).

### 1.6 History
- Row: id, task_id, ts, actor (`actor or "user"`), action, from_status, to_status, comment.
- Actions written: create, move, comment, assign, update, archive, unarchive, attach (comment=filename), detach (comment=filename). Maintenance writes move/archive with actor `maintenance`.
- `get_task(id, history_limit)`: limit None = all ASC; N = newest N (ordered ASC); `history_total` = COUNT. Also attaches `agent` (task_agent_status as dict or null), links, blockers, attachments.
- `history(task_id, limit=100 clamp 1..1000, before_id)`: newest-first page returned oldest→newest; returns (items,total); unknown task KeyError.
- `history_since(after_id, limit=500)` ASC; `max_history_id()`.
- Task public JSON: id,title,status,priority,size,assignee,description,acceptance,external_blocker,created_at,moved_at,column_order,project_id,archived_at,links[{type,value}],history[{id,task_id,ts,actor,action,from_status,to_status,comment}],history_total,blockers[ids],agent|null,attachments[{id,filename,mime,size,created_at,actor,url:"/api/tasks/{tid}/attachments/{aid}",path:<abs file path>}].
- Project public JSON: id,name,color,icon,sort_order,archived(bool),created_at,path,task_counts{status:n} (non-archived tasks only),total_tasks,needs_me,auto_merge(bool),max_workers,priority,description,goal. `needs_me` = count of non-archived tasks with agent state in (question, approval) and agent `updated_at >= now-300s`. list order: `sort_order, name`; archived hidden unless include_archived.
- Agent status JSON: task_id,state,detail,worktree,pr_url,pr_number,ci,source,updated_at.

### 1.7 Archive semantics
- Task: `archived_at` timestamp; hidden from list_tasks/board unless include_archived; not counted in project counts; excluded from `_place_in_column` neighbours; status preserved. Project: `projects.archived` 0/1 (hidden from default list; default project cannot be archived via REST).

### 1.8 Attachments
- Storage: `<attachments_dir>/<task_id>/<att_id>.<ext>`, `attachments_dir` = env KANBAN_ATTACHMENTS_DIR (expanduser) else `<db parent>/kanban_data/attachments`. Written to `.part` then renamed, inside the DB transaction; on failure rollback and unlink. Delete: row then file.
- Type from magic bytes only: PNG `\x89PNG\r\n\x1a\n`→image/png (ext png); JPEG `ff d8 ff`→image/jpeg (jpg); `GIF87a|GIF89a`→image/gif (gif); `RIFF....WEBP` (len≥12)→image/webp (webp). No SVG. Else ValueError "only PNG, JPEG, GIF or WebP images can be attached".
- Limits: >10 MiB → AttachmentTooLarge `image is {n} MB; the limit is 10 MB`; 20 per card → `a card holds at most 20 images; remove one first`.
- filename cleaning: take part after last `/` or `\`, strip control chars `\x00-\x1f\x7f`, trim, cut to 120; empty → `image.{ext}`. actor default "user".
- Also the ordering: attachments by (created_at, rowid). `path` in JSON uses `.resolve()` (absolute).

### 1.9 Project operations
- create_project(id, name, color='#F10D30', icon='' → name[:1].upper(), sort_order None → max+1, path, description, goal).
- update_project: sentinel UNSET for max_workers (None = clear to NULL); path "" → NULL; name/color/icon/sort_order/path/description/goal/priority set if not None; auto_merge bool→0/1; priority validated against high|normal|low; unknown → KeyError; no fields → returns current.
- project_sources: one per project; upsert; `last_sync_at` set by `update_source_sync_time`. get returns `{project_id,type,config(dict),last_sync_at,created_at}`.
- Project binding: only `path` (project directory) + `auto_merge` + `max_workers` + `priority` live in the DB. The "repo / se binding" is not a DB field: autopilot uses `kanban_ui/autopilot/config.py` (env KANBAN_SE_BIN default `~/.super.engineering/bin/se`, KANBAN_AUTOPILOT_ROOT, KANBAN_GH_USER, etc.) and slot files keyed by `slugify(project.name)`; git `repo_url` is stored in project_sources(type='git') config.

### 1.10 Snapshot
`snapshot()` = `{exported_at, schema_version:5, projects:[public], tasks:[public with full history]}` including archived; `save_snapshot()` writes `<repo>/snapshots/YYYY-MM-DD.json` (indent 2, ensure_ascii False) and returns the path.

### 1.11 maintenance (`python -m kanban_store.maintenance <cmd> [--db P] [--apply] [--backup-dir D] [--window-minutes N]`)
- DB default: env KANBAN_DB (expanduser) else `<repo>/tasks.db`. Opens through Store first (runs migrations); missing file → exit "database not found".
- `doctor` (read-only) JSON: db, size_mb (db + -wal), schema_version, rows{projects,tasks,task_history,task_links,task_blockers}, largest_histories (top 5 task_id→count), problems[{id,what,fix}], notes[]. Problem ids: `history-spam`, `done-as-cancelled`, `orphan-tasks`, `mcp-db-mismatch` (a project's `.mcp.json` with a kanban_mcp server whose env KANBAN_DB resolves elsewhere), `archive-rule-relabels` (rules.json rule moving done→cancelled). Notes: project path missing; no .mcp.json in project path; rules.json unreadable.
- `dedupe-history`: deletes automation update/comment rows identical (action+comment) to the previous one of the same task within window (default 5.0 min) with nothing but automation rows in between (any other actor/action resets). `--apply`: online backup first (`<db>.bak-YYYYmmdd-HHMMSS` in backup dir or db dir, via SQLite backup API), then delete in one IMMEDIATE tx. Without --apply: dry run, message on stderr.
- `restore-archived`: tasks with status cancelled whose last `move` is actor automation done→cancelled get status='done', archived_at=<that move's ts>, plus history rows (move cancelled→done and archive, actor `maintenance`, note "Restored: an auto-archive rule had relabelled this done task as cancelled. Status is done again; the task stays archived."). Backup first.
- `vacuum`: wal_checkpoint(TRUNCATE), VACUUM, checkpoint; prints before_mb/after_mb. Stop the server first.
- Output is JSON `ensure_ascii=False, indent=2`. Doctor's rules.json checks can be dropped with the rules engine.

## 2. HTTP API (kanban_ui/main.py, FastAPI; default 127.0.0.1:7777)

### 2.1 Cross-cutting
- Env: KANBAN_HOST (127.0.0.1), KANBAN_PORT (7777), KANBAN_DB, KANBAN_ACTOR (default actor "user"), KANBAN_CORS_ORIGINS (comma list; CORS middleware only when set; allow_methods/headers `*`, credentials False; also gates WS Origin), KANBAN_DEFAULT_PROJECT_ID/NAME/COLOR/ICON, KANBAN_ATTACHMENTS_DIR, KANBAN_INBOX_DIR, KANBAN_RULES_FILE, KANBAN_WEBHOOKS_FILE, KANBAN_EVENTS_INTERVAL (1 s), KANBAN_EVENTS_QUIET_ACTORS (plan-import,maintenance), KANBAN_MCP_HUMAN_ONLY, CLAUDE_BIN, KANBAN_DATA root is hardcoded `<repo>/kanban_data` (not env). Python-only extras: KANBAN_AUTOMATION_INTERVAL 60, KANBAN_INBOX_INTERVAL 5, KANBAN_RULE_LOOP_LIMIT 5, KANBAN_LOG_DIR, plus review/autopilot vars (KANBAN_REVIEW_MODEL, KANBAN_MERGE_METHOD, KANBAN_SE_BIN, KANBAN_AUTOPILOT_ROOT/EXCLUDE, KANBAN_MAIN_FRESH_EVERY, KANBAN_GH_USER, KANBAN_GIT_NAME/EMAIL, KANBAN_RUNS_DIR).
- Actor resolution (`_actor`): header `X-Kanban-Actor` (trimmed; must match `^[\w.:@()\- ]{1,64}$` unicode else 400 "X-Kanban-Actor: 1-64 chars of letters, digits, . : @ ( ) - _ or space") → if header `X-Kanban-Via: mcp-http` then `agent:mcp-http` → env KANBAN_ACTOR → "user". Header is a label, not auth. Applies to: POST/PATCH /api/tasks*, move, assign, archive, comment, blockers, attachments POST/DELETE, PUT agent-status (source).
- HTTP-MCP guard: when `X-Kanban-Via: mcp-http`, create/move to a status in KANBAN_MCP_HUMAN_ONLY → 403 with the policy message (section 3.3).
- Request models: task/move/assign/archive/comment/link/blockers/pause/settings/agent-status/connect bodies reject unknown fields (`extra=forbid` → 422). Project create/update/source bodies do NOT forbid extras. FastAPI validation errors are 422 `{"detail":[...]}`; HTTPException errors are `{"detail": "<msg>"}` with the status listed.
- Unknown task → 404 `task {id} not found`; unknown project → 404 `project {id} not found`.
- Live event feed: see 2.5. Writes call `_kick()` (wake the history tailer now).

### 2.2 Pages / static
- `GET /`, `GET /p/{project_id}`, `GET /p/{project_id}/t/{task_id}`, `GET /t/{task_id}` → the same index.html (read from disk on each request, text/html). SPA reads location.pathname.
- `GET /static/*` → static dir (app.js, styles.css, vendor/Sortable.min.js; index.html references `/static/styles.css?v=0.2.3`, `/static/app.js?v=0.2.1`, Google Fonts at runtime, inline script before body sets `data-theme`/`data-profile` from localStorage kb.theme/kb.profile or `?theme=`/`?profile=`).
- Static is embedded in the Rust binary; keep the same URLs.

### 2.3 Routes
Body shapes: Task = section 1.6 task JSON.

| Method + path | Body / query | Response | Errors / side effects |
|---|---|---|---|
| GET /api/board | q: project (or project_id alias; default DEFAULT_PROJECT_ID), include_archived=false | `{columns:[status_meta], tasks:{status:[card]}, project:{public}, archived_count}`; card = id,title,status,priority,size,assignee,external_blocker,blockers[],created_at,moved_at,archived_at,project_id,running[rule names],queued[{rule,position}],agent{}|null,worker{started,branch,worktree}|null,attachments(count) | 404 project. archived_count = archived tasks hidden (0 when include_archived). `running/queued` come from the CommandRunner (review job), `worker` from autopilot slot files |
| GET /api/projects | include_archived=false | `{projects:[public]}` | |
| POST /api/projects | `{id,name,color?,icon?,sort_order?,path?,description?(≤4000),goal?(≤2000)}` | 201 project | id regex `^[a-z][a-z0-9-]{1,31}$` else 400; duplicate 409 `project {id} already exists`; path normalized (`~` expand + abspath, "" → null, no existence check); description/goal stripped; live `{type:"project",id}` |
| PATCH /api/projects/{id} | any of name,color,icon,sort_order,path,auto_merge(bool),max_workers(int 1..20 or null=clear; "present in body" matters),priority(high|normal|low),description,goal | project | 404; path "" clears; turning auto_merge on triggers `maybe_auto_review` for every Testing card of the project; live project |
| POST /api/projects/{id}/archive | `{archived:true}` | project | 400 if default project and archived; 404; live project |
| GET /api/projects/{id}/plan-candidates | | `{items:[{file,size,modified,prio}],root}` or `{items:[],reason}` ("project has no path" / "path does not exist: ...") | 404 project |
| GET /api/system/list-md-files | q: path | same shape; `{items:[],reason:"directory not found"}` | scan, see 4.1 |
| GET /api/projects/{id}/source | | `{project_id,type,config,last_sync_at,created_at}` | 404 `no source configured for {id}` |
| DELETE /api/projects/{id}/source | | `{ok:true}` | always ok |
| POST /api/projects/{id}/source/plan-new | none | 201 `{ok,plan_md,claude_md,source}` | 404; 400 no path; 400 dir missing. Creates `PLAN.md` (template, not overwritten if exists) in project dir; writes CLAUDE.md block (plan_files ["PLAN.md"]; alias = detected or "agent-kanban"); source=plan_md `{file:"PLAN.md",absolute}` |
| POST /api/projects/{id}/source/plan-local | `{files:[rel...], file?:rel}` | 201 `{ok,imported:{created,skipped},per_file:[{file,created,skipped}],source}` | 404; 400 no path; 400 "specify at least one file in `files`"; 400 file name is claude.md/agents.md (case-insens) `{rel} holds agent instructions, not a plan — pick a plan/backlog file`; 400 outside project dir `file must be inside project directory: {rel}`; 400 not exists `plan file does not exist: {rel}`. Leading `/` stripped. Import tasks with actor `plan-import` (quiet actor), updates CLAUDE.md block listing files, source=plan_md `{files,absolute:[...]}`, sets last_sync_at |
| POST /api/projects/{id}/source/git | `{repo_url,token?=""}` | 201 `{ok,source,secret_var:"KANBAN_GIT_TOKEN_<ID_UPPER_UNDERSCORED>",note:"Issue import will be added in a future release."}` | 404; 400 "repo_url required"; token saved to `<repo>/kanban_data/.env-secrets` lines `VAR=token` (replacing existing var), chmod 0600; source=git `{repo_url}` |
| POST /api/projects/{id}/connect | `{alias?,actor?}` | connect result (3.4): `{mcp_json,alias,db,project_id,dry_run:false,claude_md:[paths]}` | 404; 400 no path; 400 on ValueError/bad JSON (e.g. not a directory, unknown project) |
| GET /api/settings | | `{max_workers_total,max_workers_per_project,max_reviewers,autopilot_enabled(bool)}` | |
| PATCH /api/settings | any of those, ints 1..20 strict, autopilot_enabled strict bool | same as GET | max_reviewers → apply new reviewer limit to the runner; autopilot turned on → wake runner (publishes `autopilot`), other toggle publishes `autopilot` |
| GET /api/agents | | `{main,workers[{project_id,project_name,task_id,title,label,branch,worktree,started,agent,stale}],jobs[],counts{workers,workers_by_project,jobs_running,jobs_queued,needs_me}}` | autopilot-derived; candidate to stub |
| GET /api/stats | q: project?, tz? (IANA, bad → UTC) | stats body (generated_at,tz,project,periods,daily[...],per_project...) | 404 project; read-only; computed from history + slot files |
| GET /api/autopilot/status | | runner status `{enabled,tick,sync,main}` | 503 `autopilot runner not started` |
| POST /api/autopilot/tick | | `{result:str}` | 503; 409 busy/off |
| GET /api/tasks/{id} | q: history_limit=200 (0..5000) | Task + `worker` | 404 |
| GET /api/tasks/{id}/history | q: limit=100 (1..1000), before_id | `{items,total,next_before_id}` where next_before_id=items[0].id iff len(items)==limit | 404 |
| POST /api/tasks | `{title,description?,acceptance?,status?=backlog,priority?=normal,size?=M,assignee?,external_blocker?,links?:[{type,value}],project_id?=default}` | 201 Task | 400 bad status/priority/size/title/link/unknown project (`unknown project: x`); 403 human-only (via mcp-http); `_kick` |
| PATCH /api/tasks/{id} | any of title,description,acceptance,priority,size,external_blocker ("" clears, null leaves) | Task | 404; 400 |
| POST /api/tasks/{id}/move | `{to_status,column_order?,comment?,expected_from?}` | Task | 404; 409 StatusConflict; 400 bad status; 403 human-only (mcp-http) |
| POST /api/tasks/{id}/assign | `{assignee: str|null}` | Task | 404 |
| POST /api/tasks/{id}/archive | `{archived?=true,comment?}` | Task | 404 |
| POST /api/tasks/{id}/comment | `{text}` (alias `comment` accepted) | 201 `{ok:true}` | 404; 400 empty |
| POST /api/tasks/{id}/links | `{type,value}` | 201 `{ok:true,added:bool}` | 404; 400 invalid. If added: live `{type:"task",id,project_id,action:"link"}`; if type=pr and card in testing: `maybe_auto_review` else `check_github_soon` |
| POST /api/tasks/{id}/blockers | `{blocker_ids:[..]}` | `{ok:true,blockers:[..]}` | 404; 400 unknown/self/cycle |
| PUT /api/tasks/{id}/agent-status | `{state,detail?,worktree?,pr_url?,pr_number?,ci?="none"}` | asdict AgentStatus | 404; 400 bad state/ci/detail>2000. source = actor. Publishes `{type:"agent",id}`; runs `maybe_auto_review`. No history row |
| DELETE /api/tasks/{id}/agent-status | | `{ok:true,deleted:bool}` | 404; publishes agent |
| POST /api/tasks/{id}/review | | `{ok:true,result:str,queued:{rule,position}|null}` | 404; 409 with refusal reason (archived / not in testing / no PR / already queued) |
| POST /api/tasks/{id}/attachments | raw body = image bytes (Content-Type ignored); q: filename (≤255) | 201 attachment JSON | 413 if Content-Length or streamed bytes >10 MiB (`image is over the 10 MB limit`); 400 not an image / 20 per card; 404 task. Live task action "attach" |
| GET /api/tasks/{id}/attachments/{att} | | file bytes, `Content-Type` = stored mime | headers `X-Content-Type-Options: nosniff`, `Cache-Control: private, max-age=31536000, immutable`, `Content-Disposition: inline`; 404 `image {att} not found on {task}` |
| DELETE /api/tasks/{id}/attachments/{att} | | `{ok:true}` | 404; live task action "detach" |
| POST /api/snapshot | | `{ok:true,path}` | writes `<repo>/snapshots/YYYY-MM-DD.json` |
| GET /api/automation/status | | `{version,db,inbox:{...},rules:{...,paused,commands:{running,queued,orphaned,finished}},events:{running,cursor,dispatched_total,last_event_at,last_errors},webhooks:{...}}` | UI only reads `.rules.paused` |
| POST /api/automation/pause | `{paused?=true}` | `{ok:true,paused}` | writes top-level `"paused"` into rules.json (atomic tmp+rename); 400 on bad file |
| GET /api/system/claude-auth-status | | `{available:false,reason:"claude binary not found"}` or `{available:true,loggedIn,authMethod,apiProvider,binary}`; on timeout `{available:true,loggedIn:false,reason:"timeout"}`; bad JSON `{..., reason:"unparseable", raw:<200 chars>}` | runs `<claude> auth status` (10 s timeout), parses stdout JSON |
| POST /api/system/claude-auth-login | | `{ok,pid,log,note}` | 404 binary missing; spawns `<claude> auth login --claudeai`, stdout+stderr to `~/Library/Logs/agent-kanban/claude-auth-login.log` (macOS-specific path), returns immediately |
| POST /api/system/pick-folder | | `{path,cancelled:false}` / `{path:null,cancelled:true[,reason:"timeout"]}` | macOS: `osascript` choose folder (Finder activate); Linux: `zenity --file-selection --directory --title=...` else 501; Windows: powershell FolderBrowserDialog; other 501. 300 s timeout; trailing `/` or `\` trimmed |
| POST /api/system/pick-file | q: default_location | same shape | macOS only (osascript choose file, types md/markdown/txt, default location arg); else 501 "file picker currently works only on macOS — enter the path manually" |
| GET /ws | websocket | see 2.5 | |
| /mcp, /sse | | HTTP MCP bridge (fastapi_mcp) | see 2.6 |

- `_resolve_claude_bin()`: env CLAUDE_BIN if executable file; else search `~/.local/bin`, `~/.npm-global/bin`, `/opt/homebrew/bin`, then PATH for `claude`; macOS fallback `~/Library/Application Support/Claude/claude-code/<version desc sorted>/claude.app/Contents/MacOS/claude`.

### 2.4 Plan-candidate scan (`_scan_md_candidates`)
- Dirs searched (non-recursive): "", docs, notes, plans, .claude, tasks. Files `.md`/`.markdown`, not dotfiles. prio from basename-no-ext regex (first match wins): `^(project[-_]?)?plan\b`=1; `^backlog\b`=2; `^tasks?\b`=3; `^todo\b`=3; `^roadmap\b`=4; contains word plan|backlog|task(s)|todo|roadmap=5; `^claude\b`=7; `^agents?\b`=8; `^readme\b`=9; none=50. Non-root dirs add +30 (none = 80). Sort (prio asc, mtime desc), cap 30. Item `{file: rel path, size, modified: mtime float, prio}`.

### 2.5 Live updates (browser)
- Mechanism: WebSocket `/ws` (push-only; client messages ignored; no auth). Origin check: no Origin OK; Origin host equals Host header OK; else must be in KANBAN_CORS_ORIGINS; else close code 1008.
- On accept server sends `{"type":"hello"}`. Per-client queue max 200, send timeout 2 s; a stalled client is dropped.
- Messages carry no data; the page refetches by REST: `{type:"task",id,project_id,action}` (action is a history action or "link"/"attach"/"detach"), `{type:"agent",id}`, `{type:"jobs",id}` (review/command jobs), `{type:"project",id}`, `{type:"autopilot"}`.
- Sources: EventFeed (below) publishes one `task` message per distinct task per batch; the REST handlers publish agent/project/link/attach/detach/autopilot; rules/commands publish jobs.
- Client behavior: reconnect backoff 1s·2^n capped 30 s; on hello refetch board/agents/open card; debounce 300 ms / max-wait 1000 ms; while disconnected poll board+projects+agents every 10 s; while connected safety reload every 60 s, plus on visibilitychange/online.
- EventFeed (history tailer, section 4.2) is the single source for task messages so MCP-originated changes (separate process writing the DB) reach browsers: poll every KANBAN_EVENTS_INTERVAL=1 s or woken by `kick()`. This is how agents' MCP writes appear live. Rust must keep a DB-tail loop (max history id cursor), since MCP processes write the DB directly.

### 2.6 HTTP MCP bridge (/mcp streamable HTTP, /sse legacy)
- Python exposes every REST operation as an MCP tool (tool names = FastAPI operation ids, NOT the 16 kanban_* names), except excluded: /api/system/*, /api/automation/pause, /api/autopilot/*, any path containing /attachments, /api/projects/{id}/source*, /api/projects/{id}/connect, any non-GET /api/projects*, non-GET /api/settings. Requests carry `X-Kanban-Via: mcp-http` (actor `agent:mcp-http` unless `X-Kanban-Actor`); `authorization` and `x-kanban-actor` headers are forwarded. Decision for spec: the stdio kanban_* tools are the contract agents use; /mcp can be served by rmcp with the same 16 tools.

## 3. kanban_mcp (stdio; FastMCP server name "agent-kanban")

### 3.1 Env
KANBAN_DB (must exist; opens with create=False; missing → FileNotFoundError reported as `{ok:false,error}` on use), KANBAN_PROJECT_ID (default scope), KANBAN_ACTOR (default "claude"), KANBAN_MCP_HUMAN_ONLY (default "done"; comma list; empty string allows all), KANBAN_URL (default http://localhost:7777; card url = `{base}/t/{task_id}`), KANBAN_DEFAULT_PROJECT_ID (via store).

### 3.2 Conventions
- Success: `{"ok":true,"data":<payload>}`; failure: `{"ok":false,"error":"<message>"}` (never raises; unknown id → `task {id} not found`).
- `_actor(explicit)` = explicit trimmed || env KANBAN_ACTOR || "claude". `_scope(project_id)`: "*" or "all" → no filter (None); given slug; else env KANBAN_PROJECT_ID; else None.
- Strict args: unknown argument names are rejected (JSON schema `additionalProperties:false`; error text `unknown argument 'x' (did you mean 'y'?); <tool> accepts: a, b, c`). Hint map: project→project_id; column→to_status/status; status→to_status; body→description/text; content→text/description; message→text/comment; comment→text; id→task_id; task→task_id; type→link_type; blockers→blocker_ids; limit→history_limit; else difflib close match (n=1).
- `short task`: `{id,title,status,priority,size,assignee,external_blocker,moved_at,blockers,project_id,archived(bool),url}`.

### 3.3 Human-only statuses rule
`check_agent_may_use(status)` (also in HTTP bridge): if the normalized status ∈ human_only() → error `'{status}' is reserved for a human (KANBAN_MCP_HUMAN_ONLY=<sorted,comma>). Move the card to 'testing' with a comment describing what was done and how it was verified; the human closes it after review.` Applied by kanban_move and kanban_create. Not applied to kanban_pull, kanban_update, assign, etc. Statuses are normalized before the check (aliases like "closed" → done are caught).

### 3.4 Tools (16, names must stay)
| Tool | Args (defaults) | Answer `data` |
|---|---|---|
| kanban_columns | none | `{columns:[status_meta], statuses:[9 ids]}` |
| kanban_projects | none | `{projects:[Project public]}` (non-archived; includes description/goal/task_counts/total_tasks/needs_me/priority/...) |
| kanban_board | project_id?, per_column=5 | `{project:{id,name,path,description,goal},total,by_status:{status:{count,first_5:[short]}}}` (only non-empty statuses; first_5 sliced by per_column, negative→0). Error `project_id is required (or set KANBAN_PROJECT_ID)` if no scope; `project {id} not found` |
| kanban_list | status?, assignee?, project_id?, include_archived=false | `{tasks:[short],count}`; status normalized (error on bad) |
| kanban_search | query, project_id? | `{tasks,count,query}`; query trimmed ≥2 chars else error `query must be at least 2 characters`; case-insensitive substring over title+description; non-archived only |
| kanban_my_active | assignee?, project_id? | `{tasks,count,assignee}`; assignee default = actor; statuses analyst, in_progress, testing |
| kanban_get | task_id, history_limit=30 | full Task public (section 1.6); history newest N (negative→0) |
| kanban_history | task_id, limit=50, before_id? | `{items,total,next_before_id}`; next_before_id = items[0].id when len(items)==clamp(limit,1..1000) (differs slightly from REST: no `id>0` check) |
| kanban_pull | task_id, assignee? (default actor) | full Task (history_limit=10) after approved→analyst; errors from pull rules (already assigned / not approved) |
| kanban_move | task_id, to_status, comment?, expected_from?, actor? | short task; human-only check; StatusConflict message as error; no column_order arg (append to end) |
| kanban_assign | task_id, assignee (required, null/"" clears), actor? | short task |
| kanban_comment | task_id, text, actor? | `{task_id,comment_added:true}` |
| kanban_create | title, description="", acceptance="", status="backlog", priority="normal", size="M", external_blocker?, actor?, project_id? | short task; project = arg || env KANBAN_PROJECT_ID || DEFAULT_PROJECT_ID; unknown project is an error; no assignee/links args |
| kanban_link | task_id, link_type, value | `{task_id,link:{type,value},added}`; error `unknown link_type: x; valid: ['memory','file','pr','url','plan']` |
| kanban_blockers | task_id, blocker_ids[], actor? | `{task_id,blockers:[..]}` |
| kanban_update | task_id, title?, description?, acceptance?, priority?, size?, external_blocker?, actor? | short task; external_blocker "" clears |

Tool descriptions are the docstrings (agents read them); keep text close. Writes land in task_history, so webhooks/rules fire via the web server's event feed within about 1 s (requires the web server running).

### 3.5 connect (`python -m kanban_mcp.connect <dir> --project SLUG [--alias] [--actor] [--db] [--no-claude-md] [--dry-run]`; REST /connect calls the same function)
- Pre: dir must exist (`not a directory: ...`); opens DB create=False; project must exist (`unknown project: x (known: ...)`).
- `.mcp.json` merge, `mcpServers.<alias>` (alias = --alias || existing entry whose args mention "kanban_mcp" || "agent-kanban"). Fresh entry:
```
{"type":"stdio","command":"<repo>/.venv/bin/python (or sys.executable)","args":["-m","kanban_mcp"],"cwd":"<repo>",
 "env":{"PYTHONPATH":"<repo>","KANBAN_DB":"<abs db>","KANBAN_PROJECT_ID":"<slug>","KANBAN_ACTOR":"claude"}}
```
  Existing entry: rewrite only command, args, cwd, type (setdefault), env.PYTHONPATH/KANBAN_DB/KANBAN_PROJECT_ID; KANBAN_ACTOR only if --actor given or absent; every other key (KANBAN_MCP_HUMAN_ONLY, KANBAN_URL, custom env) preserved. Other servers untouched. File written `indent=2` + newline, ensure_ascii False.
- RUST IMPACT: the `command/args/cwd/PYTHONPATH` must change to launch the Rust binary (e.g. command=<binary>, args=["mcp"]); detect-alias keys on "kanban_mcp" in args so the spec must define the new marker, and keep the old one recognized.
- CLAUDE.md: block between `<!-- KANBAN-BOARD-BLOCK -->` and `<!-- KANBAN-BOARD-BLOCK --> end` (marker + " end" + optional trailing "\n"), replaced if present, else appended (adds a blank line separator); file created if missing; also written to sibling AGENTS.md if it exists. Block content (template, fill `{project_name} {board_url=http://localhost:7777 (hardcoded) /p/{project_id}} {alias}`): heading `## Kanban board ({project_name})`; line `Board: <url>/p/<id> · MCP server `<alias>` (tools `mcp__<alias>__kanban_*`, configured in `.mcp.json`; project `<id>`).`; "Agent workflow rules (strict)" six numbered rules (move to in_progress before editing; kanban_comment as you work; attach PR with kanban_link(pr) then move to testing with comment, never move to done; blocked with comment; kanban_create for new work, read goal via kanban_board; pass expected_from) plus a closing paragraph; optional plan note "`PLAN.md` was imported into the board once, when connected. Editing it does not update the board — create cards with `kanban_create`." Copy the template text verbatim from `kanban_ui/automation/plan_md.py` (CLAUDE_MD_TEMPLATE).
- Result JSON: `{mcp_json,alias,db,project_id,dry_run,claude_md:[paths]}`. CLI exit 2 on error; prints "Next: restart Claude Code ..." on stderr.

## 4. Automation

### 4.1 plan_md.py (loose parser)
- Headings: regex `^##+\s+(.+?)\s*$` (level 2+ only, `#` ignored). Normalization `_norm_heading`: lower, strip non-word/space chars (emoji, punctuation), trim. Map (exact): backlog/бэклог→backlog; approved/согласовано→approved; analyst/analytics/аналитика→analyst; "in progress"/wip/in_progress/"в работе"→in_progress; testing/qa/тестирование→testing; uat/acceptance/приёмка/приемка→uat; done/closed/закрыто→done; blocked/заблокировано→blocked; cancelled/canceled/отменено→cancelled. Unmapped headings are "loose sections": tasks go to backlog with `section_label` = cleaned heading.
- Task line: `^\s*-\s*\[([ xX])\]\s+(.+?)\s*$` (dash bullets only; nested indent is accepted). Lines before the first `##` heading are ignored. Title cleaning: remove `**`, `__`, backticks; strip leading/trailing `*`/`_`/spaces; collapse whitespace. Skip empty titles and placeholders `(new tasks land here)`, `(новые задачи попадают сюда)`. ParsedTask: title, done, status, section_label, raw_title (the original text kept for dedupe).
- Import (`import_plan_md(store, project, file)`): MAX_TITLE=120: longer titles become `title[:119].rstrip()+"…"` and the full text goes to the description; dedupe: skip when any of {shortened, cleaned, raw_title} already equals a title of ANY task in the project (including archived); `[x]` → status done unless section status is cancelled; description prefix `_From section:_ **<label>**\n\n` for loose sections; created via create_task actor `plan-import`, priority normal, size M. Returns `{created,skipped}`. One-shot: no later sync.
- Template (PLAN.md): `# {name} — Plan`, blockquote with board URL `http://localhost:7777/p/{id}` and the import note, `## Backlog` + html comment, `## In progress`, `## Done`.
- NOT_PLAN_FILES = {claude.md, agents.md} (rejected by plan-local).

### 4.2 events.py (event stream: history → rules/webhooks)
- EventFeed cursor starts at max(task_history.id) at boot (no replay of downtime). Loop: dispatch_pending (up to 2000 rows, 200 per query) then wait for kick or interval. Action → event: create→task_created; move→task_moved; comment→task_commented; update|assign|archive|unarchive→task_updated; attach/detach produce no event.
- Payload: `{task:<Task public, history_limit 20>, project:<public>|null, actor, history_id, ts}` plus move: `from_status,to_status,comment`; comment: `comment`; updated: `changed_fields` (assign→["assignee"]; archive/unarchive→["archived"]; update→names parsed from comment split on ";" then ":" first part).
- Quiet actors (env KANBAN_EVENTS_QUIET_ACTORS, default plan-import,maintenance): no webhooks or rules, only counted. Otherwise: emit webhook event; for moves, rule event + `maybe_auto_review` if to_status==testing; for creates, a synthetic task_moved rule event (from_status None) + auto review if created in testing.
- After a batch: one live `task` message per distinct task (skipped if no WS clients). Status dict: running,cursor,dispatched_total,last_event_at,last_errors[10].

### 4.3 inbox.py
- Poll dir (env KANBAN_INBOX_DIR default `<repo>/kanban_data/inbox`, interval KANBAN_INBOX_INTERVAL 5 s) for top-level `*.md` (not dotfiles, not dirs, sorted). Format: optional YAML frontmatter delimited by `---` ... `\n---` (PyYAML safe_load; non-dict → treated as no frontmatter; invalid YAML → error). Fields: title (default filename minus .md, `_` and `-` → spaces), project_id (default DEFAULT_PROJECT_ID; must exist), status, priority, size, external_blocker, links list of `{type,value}`. Body split on heading `^##+\s*(acceptance(\s+criteria)?|критерии\s+приёмки)\s*$` (case-insens, multiline): before = description, after (up to the next `## word` heading) = acceptance. Created with actor `inbox`. Success → move to `inbox/processed/YYYY-MM-DD/` (collision suffix `__N`); failure → `inbox/failed/` plus `<file>.error` containing timestamp and message. Status exposes imported_total, failed_total, last 10 imports/errors. Rust needs a YAML-frontmatter parser (serde_yaml) if kept.

### 4.4 webhooks.py
- Config `KANBAN_WEBHOOKS_FILE` (default `<repo>/kanban_data/webhooks.json`), hot-reloaded by mtime: `{"webhooks":[{name,url,events[],project_id|null,format,enabled(default true)}]}`. Valid events: task_created, task_moved, task_commented, task_updated. Formats: generic (POST `{event,ts,...payload}`), slack and telegram (POST `{"text": line}`; telegram chat_id is in the URL). Validation: url required, events non-empty and valid, format valid; invalid hooks skipped and reported in last_errors.
- Text lines: created `+ [{project name}] {id} "{title≤60}" -> {status}`; moved `-> [proj] id "title": from -> to[ - comment]`; commented `[comment] [proj] id "title": {comment[:120]}`; updated `[edit] [proj] id "title" updated: {fields}`.
- Dispatch: per matching hook (event listed; project_id null or equals task.project_id) fire-and-forget POST, 10 s timeout, status code ≥400 counted as failure. Status: delivered_total, failed_total, last 20 deliveries `{ts,name,event,status_code,ms}`, last 10 errors.

### 4.5 rules.py (rules.json engine; summary: to be cut) and what remains needed
- Engine summary: file `kanban_data/rules.json` (`{paused, rules:[{name,enabled,project_id,trigger,action,repeat_every,wip_limit}]}`), hot reload; polling every 60 s (triggers task_idle, task_count_in_status, blockers_done) and reactive (task_moved, from events); actions move_to, add_comment, set_priority, assign, archive, run_command; once-per-episode via rule_firings; loop guard 5 firings/10 min; actor `automation`.
- Still needed after cutting (the built-in review job and UI depend on them):
  - CommandRunner: runs the review job `python -m kanban_ui.review <task_id> <mode>` under key `builtin:review` (and `builtin:review-auto`), `max_runs=3`, `max_concurrent`=settings.max_reviewers; one process per (key, task); FIFO queue per key; exit code 75 does not count as a run; max_runs reached → card moved to `blocked` by `automation` with an explanatory comment; processes start in their own session so server restarts do not kill them; state persisted in `command_jobs` (+ `command_runs` counters, reset when a human moves out of blocked); restore on startup checks pid + `ps -o lstart=` start time; ORPHAN_TTL 7 days; log file default `<kanban_data>/logs/<slug>.log`.
  - `rules_status()["commands"]` = `{running:[{rule,task_id,pid,started_at}],queued:[{rule,task_id,queued_at}],orphaned,finished}` feeds `/api/board` card `running`/`queued` and `/api/agents` jobs.
  - Global pause (`paused` in rules.json) is read by `/api/automation/status`, the UI Pause/Resume button, and the autopilot tick (skipped when paused). If the engine is cut, keep a pause flag (file or `settings`) for commands and autopilot, plus POST /api/automation/pause and `automation/status.rules.paused`.
  - Live `{type:"jobs",id}` messages whenever a job queues/starts/finishes.
  - `kanban_ui.review` and `kanban_ui.autopilot` (maybe_auto_review, check_github_soon, sweep) call these; if they are out of scope for the rewrite, the related routes (review, autopilot, agents, stats, settings autopilot/max_reviewers, agent-status PUT side effects) become stubs.

## 5. Frontend (kanban_ui/static: app.js 2797 lines, index.html 518, styles.css 2404, vendor/Sortable.min.js)

### 5.1 UI features and API calls
| Area | Features | API |
|---|---|---|
| Boot/routing | URL `/p/{slug}`, card links `/p/{slug}/t/{id}`, `/t/{id}`; last project in localStorage `kb.lastProject`; popstate; title falls back to first active project; initial load of linked card sets project and shows archived if card archived | GET /api/projects?include_archived=true; GET /api/tasks/{id}?history_limit=0 |
| Sidebar | project list, counts, running-worker badges, needs-me badges, collapse (kb.sidebar), archive project toggle | GET /api/projects; (agents data) |
| Board | 9 columns, cards (priority chip, size, assignee, age labels for approved/analyst/in_progress/testing/uat/blocked, agent chips with stale 5 min, CI icons, worker/working animation, queued/running chips, attachments count), column collapse/expand (kb.collapsedCols/kb.expandedCols), per-column scroll preserved, archived toggle (kb.archiveOpen) | GET /api/board?project=&include_archived= |
| Drag-drop | SortableJS; move across/within columns with target index | POST /api/tasks/{id}/move `{to_status,column_order,expected_from?}` |
| Quick-add | per-column inline add | POST /api/tasks |
| Search + filter chips | client-side: text, `prio:*`, `blocked`, `assignee:*`; keys `/ ? n t p \ r Esc` | none |
| Task modal | edit title/priority/size/assignee/description/acceptance/external blocker; history (HISTORY_LIMIT 200, "older entries" notice); links add; comment; blockers display; worker panel; Approve button; Review button + auto-merge toggle; archive/unarchive; copy card link; images (upload, paste, drop, delete) | GET /api/tasks/{id}?history_limit=200; PATCH /api/tasks/{id}; POST …/assign; POST …/links; POST …/comment; POST …/archive; POST …/move (approve); POST …/review; PATCH /api/projects/{id} `{auto_merge}`; POST …/attachments?filename= (raw bytes, via fetch not api()); DELETE attachment url |
| New task modal | all fields, links, pending images sent after create | POST /api/tasks; POST attachments |
| Project modal | create/edit (id slug auto-fill from name, color swatches, icon, path with native picker, description, goal, priority, max_workers, plan source wizard tabs: new / local plan files with candidate list / git), connect to MCP | POST/PATCH /api/projects; POST /api/system/pick-folder; GET /api/system/list-md-files; GET /api/projects/{id}/plan-candidates; GET/POST …/source…; POST …/connect |
| Settings modal | agent limits (max_workers_total, per_project, max_reviewers), autopilot toggle + status (polled every 5 s) + Tick now, profile select, snapshot | GET/PATCH /api/settings; GET /api/autopilot/status; POST /api/autopilot/tick; POST /api/snapshot |
| Agents panel | right drawer: kanban-main, workers, jobs; elapsed clock tick 60 s; row click opens card | GET /api/agents |
| Statistics | modal with period (today/7d/30d/all; kb.statsPeriod), per-project table, daily SVG chart; browser tz via Intl | GET /api/stats?project=&tz= |
| Header | theme toggle (kb.theme), profile cycle standard/cyberpunk/horizon (kb.profile), Claude auth indicator (poll 60 s; click starts login), automation pause/resume banner (poll 30 s), live dot | GET /api/system/claude-auth-status; POST …/claude-auth-login; GET /api/automation/status; POST /api/automation/pause |
| Live | WebSocket /ws (section 2.5) | GET /ws |
| Misc | middle-click horizontal pan, toast, error format `HTTP {status}: {body text}` (the UI string-matches "HTTP 404") | |
- `api()` helper: `fetch(path,{method, headers:{Content-Type:application/json}, body: JSON})`; non-OK throws `Error("HTTP <status>: <body text>")`; 204 → null. The UI never sends `X-Kanban-Actor` (actor = server KANBAN_ACTOR = "user"). Rust must keep error body text readable (FastAPI `{"detail": ...}` form).
- localStorage keys: kb.sidebar, kb.collapsedCols, kb.expandedCols, kb.archiveOpen, kb.theme, kb.profile, kb.lastProject, kb.statsPeriod.
- index.html: one inline script (theme/profile pre-apply), modals ids: modal, new-modal, stats-modal, agents-modal, settings-modal, proj-modal; loads Sortable from `/static/vendor/Sortable.min.js` then `/static/app.js` (classic script, not a module; globals).

### 5.2 Proposed ES-module split (app.js is currently a single classic script with shared globals `state`, `$`, `api`)
Modules under `/static/js/`, entry `main.js` loaded with `<script type="module">`; Sortable stays a global script before it.
1. `core.js`: `$`, `$$`, `escapeHTML`, `api`, `toast`, constants (STATUS_TITLE, LS keys), `state` object, localStorage helpers (`_loadJSON`, `saveCollapsed`), time helpers (`localTime`, `ageLabel`, `elapsed*`), `httpErrorMessage`, `safeUrl`.
2. `router.js`: `parseRoute`, `parseTaskRoute`, `navigateTo`, popstate wiring.
3. `sidebar.js`: renderSidebar, project rows, needs-me and running badges, sidebar toggle, `loadProjects`.
4. `board.js`: render, cardEl, chips (agent/prio/queued), column collapse, scroll save/restore, task counts, loadBoard/catchUpBoard, Sortable drag-drop (`handleDrop`), quick-add, archived toggle.
5. `filters.js`: search, filter chips, `matchesFilters`/`applyFilters`, keyboard shortcuts, middle-click pan.
6. `task-modal.js`: open/reload/close, section painting with fetch sequencing, save, links, comment, history render, archive, approve, copy link, worker panel, field fit.
7. `review.js`: review button, auto-merge toggle, queued chips, `refreshOpenReview`.
8. `images.js`: upload/paste/drop, thumbnails, pending images for the new-task dialog.
9. `new-task.js`: new-task modal (`openNewModal`, `createTask`).
10. `project-modal.js`: project create/edit, source wizard (plan candidates, tabs, git), connect, folder picker.
11. `settings.js`: settings modal, agent limits, autopilot status/tick, snapshot, profile, theme toggle.
12. `agents.js`: agents panel + `loadAgents`/elapsed clock; `stats.js`: statistics modal and SVG chart.
13. `live.js`: WebSocket, debounce schedulers (`scheduleBoardReload`, `scheduleAgentsReload`, `scheduleStatsReload`), `onLiveMessage`, live dot, fallback polling, visibility/online hooks.
14. `status-bar.js` (header): Claude auth indicator, automation pause banner, theme/profile apply.
- (Merge 12 and 14 into neighbours to land on ~10-12 modules.) Circular imports are the main risk (board ↔ task-modal ↔ live): put shared mutable `state` and a tiny event bus (e.g. `emit("board:reload")`) in `core.js` and register handlers in `main.js` instead of cross-importing.
- Embedding notes: serve index.html, styles.css, js modules, Sortable with correct MIME (`text/javascript`); the `?v=` query strings are cache-busters; Google Fonts load from the CDN at runtime.

## 6. Rust compatibility checklist (must-keep)
- DB file opened in place; migration v2..v13 semantics; `meta.schema_version`, `meta.next_id`.
- All REST paths above, status codes and `{"detail": ...}` error bodies, the 409 StatusConflict contract, `X-Kanban-Actor`/`X-Kanban-Via` handling and 403 human-only on the bridge.
- 16 MCP tool names with `{ok,data|error}` envelopes, strict argument checking and the human-only rule.
- WebSocket `/ws` hello + message types; DB-tail loop so MCP-process writes (separate processes) reach the browser and webhooks.
- `.mcp.json` / CLAUDE.md block generator (command/args must point at the Rust binary; keep recognizing the old `kanban_mcp` marker for alias detection).
- Attachment storage layout and magic-byte sniffing; plan_md parser rules; inbox/webhooks formats; maintenance commands (doctor/dedupe-history/restore-archived/vacuum) and their `--apply` backup behavior.
- OS-specific bits to port or stub: osascript/zenity/PowerShell pickers (501 where unsupported), `claude` binary discovery, macOS-only log path `~/Library/Logs/agent-kanban`, `ps -o lstart=` process identity.