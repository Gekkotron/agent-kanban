# Live updates over WebSocket (card T-315) — design

## Why

The board polls every 10 s and an open card never refreshes: a comment or a status change from an
agent only shows up after reopening the card. The user wants the board and an open card to update in
real time.

## Goals / non-goals

- Board, open card (comments, history, worker status) and the Settings dialog's Autopilot status
  update within about a second of a change, whoever made it (UI, REST, MCP over HTTP or stdio,
  agents, the sync, the review runner).
- Non-goal: sending data over the socket. Messages only say *what* changed; the page reloads it
  through the existing REST endpoints.
- Anti-goal: a dead socket must never leave the page stale — fall back to polling.

## Approaches

- **One WebSocket endpoint with "something changed" messages** — chosen (approved). Built in
  (`uvicorn[standard]` ships `websockets`), one channel for everything.
- Server-Sent Events: also fine for one-way updates; the user asked for WebSocket.
- Full payloads over the socket: duplicates the REST serialization and its tests.

## Design

**Server.** A small hub (`kanban_ui/live.py`): a set of connected sockets and
`publish(message: dict)`, which never raises and never blocks the caller (a slow or dead client is
dropped). Endpoint `GET /ws` (WebSocket): accepts, sends `{"type": "hello"}`, then only pushes; it
ignores what the client sends. Excluded from the MCP bridge. Messages:

| `type` | extra fields | published when |
| --- | --- | --- |
| `task` | `id`, `project_id`, `action` | every new `task_history` row the event feed reads (all actions, including quiet actors) — covers writes from other processes |
| `agent` | `id` | `PUT` / `DELETE /api/tasks/{id}/agent-status` |
| `jobs` | `id` (card) | a run_command / review job is queued, starts or finishes |
| `autopilot` | — | a tick or sync finishes, or the switch changes |
| `project` | `id` | a project is created, updated or archived |

**Client (`app.js`).** Connects to `ws(s)://<host>/ws` at load. On a message: `task`/`agent`/`jobs`
for the current project → reload the board (debounced 300 ms); if the open card is that `id` → reload
it in place, keeping scroll position and any text being typed in the comment box; `project` →
reload the project list; `autopilot` → refresh the Autopilot status if Settings is open. Reconnects
with backoff (1 s doubling to 30 s). While connected, the 10 s board poll stops; while disconnected,
it runs as today. A small dot in the top bar: green "Live", grey "Offline — polling".

## Left to the builder

Hub internals (per-client send queue or `asyncio.wait_for` on send), where exactly each publish call
sits, test layout, the dot's markup.
