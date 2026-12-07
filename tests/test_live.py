"""Live updates: the /ws hub and its publish points."""
from __future__ import annotations

import asyncio
import threading
import time

import pytest
from fastapi.testclient import TestClient

from kanban_ui import live, main
from kanban_ui.automation import rules as rules_mod
from kanban_ui.review import REVIEW_KEY


@pytest.fixture(scope="module")
def client():
    with TestClient(main.app) as c:
        if main._store.get_project("lv") is None:
            main._store.create_project("lv", "LV")
        yield c


@pytest.fixture
def ws(client):
    with client.websocket_connect("/ws") as sock:
        assert sock.receive_json() == {"type": "hello"}
        yield sock


@pytest.fixture
def started(monkeypatch):
    jobs: list[dict] = []

    def fake_start(self, job):
        jobs.append(job)
        self._running[(job["key"], job["task_id"])] = {**job, "pid": None, "started_at": "now"}

    monkeypatch.setattr(rules_mod.CommandRunner, "_start", fake_start)
    yield jobs
    for k in [k for k in rules_mod._commands._running if k[0] == REVIEW_KEY]:
        rules_mod._commands._running.pop(k)
    rules_mod._commands._queues.pop(REVIEW_KEY, None)
    for row in main._store.list_command_jobs():
        if row["rule_key"] == REVIEW_KEY:
            main._store.delete_command_job(REVIEW_KEY, row["task_id"])


def _wait_for(sock, pred, timeout=6.0):
    """Receive until a message satisfies pred; fail after the deadline."""
    deadline = time.monotonic() + timeout
    seen = []
    result: dict = {}

    def reader():
        try:
            while True:
                m = sock.receive_json()
                seen.append(m)
                if pred(m):
                    result["m"] = m
                    return
        except Exception:  # noqa: BLE001
            return

    t = threading.Thread(target=reader, daemon=True)
    t.start()
    t.join(max(0.0, deadline - time.monotonic()))
    assert "m" in result, f"no matching message, saw {seen}"
    return result["m"]


def _card(status="backlog"):
    return main._store.create_task("live", project_id="lv", status=status)


def test_hello_on_connect(client):
    with client.websocket_connect("/ws") as sock:
        assert sock.receive_json() == {"type": "hello"}


def test_task_move_is_published(client, ws):
    t = _card()
    assert client.post(f"/api/tasks/{t.id}/move", json={"to_status": "approved"}).status_code == 200
    m = _wait_for(ws, lambda m: m.get("type") == "task" and m["id"] == t.id and m["action"] == "move")
    assert m["project_id"] == "lv"


def test_history_row_from_store_is_published(client, ws):
    t = _card()
    main._store.add_comment(t.id, "from another process", actor="someone")
    main._feed.kick()
    _wait_for(ws, lambda m: m.get("type") == "task" and m["id"] == t.id and m["action"] == "comment")


def test_quiet_actor_rows_are_published(client, ws):
    t = _card()
    main._store.add_comment(t.id, "bulk", actor="maintenance")
    main._feed.kick()
    _wait_for(ws, lambda m: m.get("type") == "task" and m["id"] == t.id and m["action"] == "comment")


def test_agent_status_is_published(client, ws):
    t = _card()
    r = client.put(f"/api/tasks/{t.id}/agent-status", json={"state": "working"})
    assert r.status_code == 200
    _wait_for(ws, lambda m: m == {"type": "agent", "id": t.id})
    assert client.delete(f"/api/tasks/{t.id}/agent-status").status_code == 200
    _wait_for(ws, lambda m: m == {"type": "agent", "id": t.id})


def test_jobs_published_on_review_submit(client, ws, started):
    t = _card("testing")
    main._store.set_agent_status(t.id, state="working", source="test",
                                 pr_url="https://github.com/o/r/pull/1")
    r = client.post(f"/api/tasks/{t.id}/review")
    assert r.status_code in (200, 202), r.text
    _wait_for(ws, lambda m: m == {"type": "jobs", "id": t.id})


def test_project_update_is_published(client, ws):
    r = client.patch("/api/projects/lv", json={"name": "LV2"})
    assert r.status_code == 200
    _wait_for(ws, lambda m: m == {"type": "project", "id": "lv"})


def test_publish_from_thread(client, ws):
    # a plain worker thread, like AutopilotRunner's to_thread calls
    t = threading.Thread(target=live.publish, args=({"type": "autopilot"},))
    t.start()
    t.join()
    _wait_for(ws, lambda m: m == {"type": "autopilot"})


def test_dead_client_is_dropped(client):
    before = live.client_count()
    with client.websocket_connect("/ws") as a:
        a.receive_json()
        with client.websocket_connect("/ws") as b:
            b.receive_json()
            assert live.client_count() == before + 2
        deadline = time.monotonic() + 3
        while live.client_count() != before + 1 and time.monotonic() < deadline:
            time.sleep(0.02)
        live.publish({"type": "autopilot"})
        assert _wait_for(a, lambda m: m == {"type": "autopilot"})
        assert live.client_count() == before + 1


def test_ws_hidden_from_mcp():
    ws_routes = [r for r in main.app.routes if getattr(r, "path", "") == "/ws"]
    assert ws_routes
    from fastapi.routing import APIRoute
    assert not any(isinstance(r, APIRoute) for r in ws_routes)
    assert not any("live_socket" in op for op in main._mcp_http.operation_map)


def test_project_create_is_published(client, ws):
    pid = f"lv-{int(time.time()) % 100000}"
    assert client.post("/api/projects", json={"id": pid, "name": "New"}).status_code == 201
    _wait_for(ws, lambda m: m == {"type": "project", "id": pid})


def test_feed_skips_lookups_without_clients(monkeypatch):
    from kanban_ui.automation.events import EventFeed
    store = main._store
    _card()
    feed = EventFeed(store)
    row = store.history_since(0, limit=1)[0]
    calls = []
    real = store.get_task
    monkeypatch.setattr(store, "get_task", lambda *a, **k: calls.append(a) or real(*a, **k))
    assert live.client_count() == 0
    feed._publish_live(row.task_id, row.action)
    assert calls == []


def test_stalled_client_is_dropped(client, monkeypatch):
    monkeypatch.setattr(live, "SEND_TIMEOUT", 0.2)
    real_send = live.WebSocket.send_json
    slow = {}

    async def send(self, data, *a, **k):
        if slow.get("ws") is self and data.get("type") != "hello":
            await asyncio.sleep(5)  # a stalled peer
        return await real_send(self, data, *a, **k)

    monkeypatch.setattr(live.WebSocket, "send_json", send)
    before = live.client_count()
    with client.websocket_connect("/ws") as good:
        good.receive_json()
        with client.websocket_connect("/ws") as bad:
            bad.receive_json()
            assert live.client_count() == before + 2
            slow["ws"] = list(live._clients)[-1]
            live.publish({"type": "autopilot"})
            _wait_for(good, lambda m: m == {"type": "autopilot"})
            deadline = time.monotonic() + 3
            while live.client_count() != before + 1 and time.monotonic() < deadline:
                time.sleep(0.02)
            assert live.client_count() == before + 1
            live.publish({"type": "project", "id": "x"})
            _wait_for(good, lambda m: m == {"type": "project", "id": "x"})


def test_foreign_origin_is_rejected(client):
    from starlette.websockets import WebSocketDisconnect
    before = live.client_count()
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws", headers={"origin": "https://evil.example"}):
            pass
    assert live.client_count() == before


def test_same_host_origin_is_accepted(client):
    with client.websocket_connect("/ws", headers={"origin": "http://testserver"}) as sock:
        assert sock.receive_json() == {"type": "hello"}


def test_configured_cors_origin_is_accepted(client, monkeypatch):
    monkeypatch.setenv("KANBAN_CORS_ORIGINS", "https://web.example, https://other.example")
    with client.websocket_connect("/ws", headers={"origin": "https://web.example"}) as sock:
        assert sock.receive_json() == {"type": "hello"}


def test_link_add_is_published(client, ws):
    t = _card()
    r = client.post(f"/api/tasks/{t.id}/links", json={"type": "pr", "value": "https://github.com/o/r/pull/9"})
    assert r.status_code == 201, r.text
    m = _wait_for(ws, lambda m: m.get("type") == "task" and m["id"] == t.id and m["action"] == "link")
    assert m["project_id"] == "lv"


def test_feed_burst_keeps_client_connected(client, ws):
    from kanban_ui.automation.events import EventFeed
    tasks = [_card() for _ in range(5)]
    feed = EventFeed(main._store)
    for i in range(250):
        main._store.add_comment(tasks[i % 5].id, f"c{i}", actor="someone")
    before = live.client_count()
    assert asyncio.run(feed.dispatch_pending()) >= 250
    for t in tasks:
        _wait_for(ws, lambda m, t=t: m.get("type") == "task" and m["id"] == t.id)
    assert live.client_count() == before
