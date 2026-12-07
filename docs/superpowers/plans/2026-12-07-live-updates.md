# Live Updates Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Push "something changed" messages over a WebSocket so the board, an open card and the Autopilot status update in real time (card T-315).

**Architecture:** A hub module (`kanban_ui/live.py`) holds connected sockets and a thread-safe `publish()`. `GET /ws` registers clients. The event feed, the agent-status endpoints, the command runner, the autopilot runner and the project endpoints call `publish()`. The page connects, reloads what a message names through the existing REST endpoints, and falls back to polling when disconnected.

**Tech Stack:** FastAPI WebSocket (uvicorn[standard] / websockets), asyncio, vanilla JS, pytest + Starlette `TestClient.websocket_connect`.

**Spec:** `docs/superpowers/specs/2026-12-07-live-updates-design.md`

## Global Constraints

- Message types and fields exactly as the spec's table: `hello`; `task` {`id`, `project_id`, `action`}; `agent` {`id`}; `jobs` {`id`}; `autopilot` {}; `project` {`id`}. JSON objects with a `type` key.
- `publish()` never raises and never blocks its caller; it is safe to call from the event loop and from worker threads (`asyncio.to_thread`). A client whose send fails or stalls (> 2 s) is dropped.
- `/ws` is not exposed through the HTTP MCP bridge.
- Client: board reload debounced 300 ms; reconnect backoff 1 s doubling to 30 s; the 10 s board poll runs only while disconnected; top-bar dot "Live" / "Offline — polling".
- No absolute home paths (`/Users/...`) in any tracked file. Commits as Gekkotron (`git -c user.name=Gekkotron -c user.email=60887050+Gekkotron@users.noreply.github.com commit`), message ending `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`; stage only the files you changed.
- Tests: `.venv/bin/python -m pytest -q`. Never restart or write to the live board on port 7777.

## Review Focus

- A write made by another process (MCP stdio writes straight to SQLite) still produces a `task` message — through the event feed, not the REST handler. (Task 1 `test_history_row_from_store_is_published`.)
- Quiet actors (`plan-import`, `maintenance`) skip rules/webhooks but must still reach the page. (Task 1 `test_quiet_actor_rows_are_published`.)
- A client that disconnects mid-stream doesn't break publishing to others. (Task 1 `test_dead_client_is_dropped`.)
- `publish()` called from a worker thread delivers. (Task 1 `test_publish_from_thread`.)
- Typing in the open card's comment box is not wiped by a live reload. (Task 2, manual check in Step 3.)

---

### Task 1: Server — hub, `/ws`, publish points

**Files:**
- Create: `kanban_ui/live.py`
- Modify: `kanban_ui/main.py` (endpoint, `_MCP_EXCLUDED`, agent-status PUT/DELETE, project create/update/archive endpoints, hub start in `lifespan`)
- Modify: `kanban_ui/automation/events.py` (`EventFeed.dispatch_pending`: publish one `task` message per row read, before the quiet-actor check)
- Modify: `kanban_ui/automation/rules.py` (`CommandRunner`: publish `jobs` when a job is queued, started, finished)
- Modify: `kanban_ui/autopilot/runner.py` (publish `autopilot` after each tick/sync result and in `wake()`)
- Modify: `docs/INTEGRATION.md` (a short "Live updates" section with the message table), `docs/openapi.yaml` only if `make openapi` changes it
- Test: `tests/test_live.py`

**Interfaces:**
- Produces (`kanban_ui/live.py`): `publish(message: dict) -> None`; `async register(ws: WebSocket) -> None` (accept, send `{"type":"hello"}`, keep the socket until it closes); `bind_loop(loop: asyncio.AbstractEventLoop) -> None` (called in `lifespan` startup so thread callers can use `call_soon_threadsafe`); `client_count() -> int` (for tests and status).
- `GET /ws` → `await live.register(websocket)`.

- [ ] **Step 1: Write failing tests** in `tests/test_live.py` (use `TestClient(main.app)` and `client.websocket_connect("/ws")`; read messages with `ws.receive_json()` and skip unrelated ones until the expected one or a short deadline):
  - `test_hello_on_connect`.
  - `test_task_move_is_published`: POST a move → a `task` message with that `id`, its `project_id` and `action == "move"`.
  - `test_history_row_from_store_is_published`: a direct `main._store.add_comment(...)` (no REST) → `task` message (via the feed).
  - `test_quiet_actor_rows_are_published`: a store write with `actor="maintenance"` → `task` message.
  - `test_agent_status_is_published`: PUT agent-status → `agent` message with the id; DELETE → another.
  - `test_jobs_published_on_review_submit`: with the `started` fake from `tests/test_review_api.py` (copy the fixture pattern), POST review → `jobs` message with the card id.
  - `test_project_update_is_published`: PATCH a project → `project` message.
  - `test_publish_from_thread`: `await asyncio.to_thread(live.publish, {"type":"autopilot"})` (or `threading.Thread`) → the client receives it.
  - `test_dead_client_is_dropped`: two clients, close one, publish → the other still receives; `client_count()` back to 1.
  - `test_ws_hidden_from_mcp`: no `/ws` route id in `main._MCP_EXCLUDED`-filtered tool list (follow `test_http_mcp_hides_settings_writes` in `tests/test_api.py`), or assert the route isn't an `APIRoute` the bridge exposes.
- [ ] **Step 2:** `.venv/bin/python -m pytest tests/test_live.py -q` → fails.
- [ ] **Step 3: Implement** per Interfaces and Global Constraints (sends via per-client tasks with a 2 s timeout; `publish` from a non-loop thread goes through the bound loop; before `bind_loop`, `publish` is a no-op).
- [ ] **Step 4:** `.venv/bin/python -m pytest -q` → all pass.
- [ ] **Step 5: Commit** `feat(live): push change notifications over /ws`.

---

### Task 2: Client — live reloads, fallback polling, status dot

**Files:**
- Modify: `kanban_ui/static/app.js` (connect, dispatch, backoff, poll switch, open-card reload), `kanban_ui/static/index.html` (dot in `.topbar__actions`), `kanban_ui/static/styles.css`

**Interfaces:**
- Consumes: Task 1's `/ws` messages.
- Produces: `connectLive()`, `onLiveMessage(msg)`, `reloadOpenTask(id)` in `app.js`.

Copy: dot title "Live updates" (connected) / "Offline — polling every 10 s" (disconnected); visible label next to the dot: none (dot only, 8 px, green `#2ea043` / grey).

- [ ] **Step 1: Implement.** URL from `location` (`ws:` or `wss:`). `onLiveMessage`: `task`/`agent`/`jobs` → if `msg.project_id` is absent or equals the current project, debounced `loadBoard()`; if `state.modalTask?.id === msg.id` → `reloadOpenTask(msg.id)`, which re-fetches the card and re-renders the modal sections without closing it, keeping the comment textarea's value, focus and the panel's scroll position; `project` → `loadProjects()`; `autopilot` → `refreshAutopilot()` if the Settings dialog is open. The existing 10 s `setInterval` board poll becomes conditional on "not connected". Find how the modal renders today (`openTaskModal`) and reuse its render functions rather than reopening.
- [ ] **Step 2:** `node --check kanban_ui/static/app.js`; `.venv/bin/python -m pytest -q` → pass.
- [ ] **Step 3: Throwaway board** on port 7790 (`KANBAN_DB`, `KANBAN_RULES_FILE` with `{"rules":[]}`, `KANBAN_INBOX_DIR`, `KANBAN_WEBHOOKS_FILE` in a scratch dir, `KANBAN_PORT=7790`). With a small Python `websockets` client, connect to `ws://127.0.0.1:7790/ws`, create and move a card with curl, and show the received messages. Stop the server.
- [ ] **Step 4: Commit** `feat(ui): live board and card updates`.
