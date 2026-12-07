"""GET/PATCH /api/settings and per-project max_workers."""
from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from kanban_ui import main


@pytest.fixture(scope="module")
def client():
    with TestClient(main.app) as c:
        yield c


@pytest.fixture(autouse=True)
def reset_settings(fake_runner):  # fake_runner outlives the reset: never a real tick
    yield
    main._store.update_settings(max_workers_total=4, max_workers_per_project=2, max_reviewers=1,
                              autopilot_enabled=0)


def test_get_settings_defaults(client):
    assert client.get("/api/settings").json() == {
        "max_workers_total": 4, "max_workers_per_project": 2, "max_reviewers": 1,
        "autopilot_enabled": False}


def test_patch_settings(client):
    r = client.patch("/api/settings", json={"max_workers_total": 6})
    assert r.status_code == 200 and r.json()["max_workers_total"] == 6
    assert client.get("/api/settings").json()["max_workers_total"] == 6


@pytest.mark.parametrize("body", [
    {"max_workers_total": 0}, {"max_workers_total": 21}, {"max_workers_total": True},
    {"max_workers_total": 2.5}, {"max_workers_total": "3"}, {"bogus": 1}])
def test_settings_reject_bad_values(client, body):
    assert client.patch("/api/settings", json=body).status_code == 422
    assert client.get("/api/settings").json() == {
        "max_workers_total": 4, "max_workers_per_project": 2, "max_reviewers": 1,
        "autopilot_enabled": False}


def test_project_max_workers_patch(client):
    main._store.create_project("mwp", "MWP")
    r = client.patch("/api/projects/mwp", json={"max_workers": 3})
    assert r.status_code == 200 and r.json()["max_workers"] == 3
    assert client.patch("/api/projects/mwp", json={"name": "Renamed"}).json()["max_workers"] == 3
    assert client.patch("/api/projects/mwp", json={"max_workers": None}).json()["max_workers"] is None
    assert client.patch("/api/projects/mwp", json={"max_workers": 0}).status_code == 422


def test_project_high_priority_patch(client):
    main._store.create_project("hpp", "HPP")
    assert client.get("/api/projects").json()["projects"][-1]["high_priority"] is False
    r = client.patch("/api/projects/hpp", json={"high_priority": True})
    assert r.status_code == 200 and r.json()["high_priority"] is True
    assert client.patch("/api/projects/hpp", json={"name": "Renamed"}).json()["high_priority"] is True
    assert client.patch("/api/projects/hpp", json={"high_priority": 1}).status_code == 422
    assert client.patch("/api/projects/hpp", json={"high_priority": False}).json()["high_priority"] is False


def test_autopilot_enabled_default_false(client):
    assert client.get("/api/settings").json()["autopilot_enabled"] is False
    r = client.patch("/api/settings", json={"autopilot_enabled": True})
    assert r.status_code == 200 and r.json()["autopilot_enabled"] is True
    assert client.get("/api/settings").json()["autopilot_enabled"] is True


@pytest.mark.parametrize("value", [1, "true"])
def test_autopilot_enabled_rejects_non_bool(client, value):
    assert client.patch("/api/settings", json={"autopilot_enabled": value}).status_code == 422
    assert client.get("/api/settings").json()["autopilot_enabled"] is False


@pytest.fixture(autouse=True)
def fake_runner(client):
    calls = {"tick": 0, "sync": 0}

    def tick(force=False):
        calls["tick"] += 1
        return "fake tick"

    def sync():
        calls["sync"] += 1
        return "synced 0 card(s)"

    runner = main._autopilot
    old = runner._tick_fn, runner._sync_fn
    runner._tick_fn, runner._sync_fn = tick, sync
    yield calls
    runner._tick_fn, runner._sync_fn = old


def test_autopilot_status_endpoint(client, fake_runner):
    body = client.get("/api/autopilot/status").json()
    assert body["enabled"] is False
    assert set(body["tick"]) == {"last_at", "last_result", "last_error", "running"}
    assert set(body["sync"]) == set(body["tick"])
    assert fake_runner == {"tick": 0, "sync": 0}


def test_autopilot_tick_endpoint_off_is_409(client, fake_runner):
    assert client.post("/api/autopilot/tick").status_code == 409
    assert fake_runner["tick"] == 0


def test_autopilot_tick_endpoint_on(client, fake_runner):
    main._store.update_settings(autopilot_enabled=1)
    for _ in range(40):  # the loop's own startup tick may be in flight for a moment
        r = client.post("/api/autopilot/tick")
        if r.status_code != 409:
            break
        time.sleep(0.05)
    assert r.status_code == 200, r.text
    assert r.json() == {"result": "fake tick"}


def test_autopilot_endpoints_hidden_from_mcp():
    routes = [r for r in main.app.routes if getattr(r, "path", "").startswith("/api/autopilot/")]
    assert len(routes) == 2
    assert all(r.unique_id in main._MCP_EXCLUDED for r in routes)
