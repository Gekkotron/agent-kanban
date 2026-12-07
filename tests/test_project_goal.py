"""Project description + goal: store, REST, MCP and the agent-facing text."""
from __future__ import annotations

import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from kanban_mcp import server
from kanban_store import Store
from kanban_ui import main
from kanban_ui.automation import plan_md

# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------


def test_new_project_has_empty_description_and_goal(store):
    p = store.get_project("proj")
    assert p.description == "" and p.goal == ""
    assert p.to_public()["goal"] == ""


def test_create_project_with_description_and_goal(store):
    p = store.create_project("g", "G", description="A board.", goal="Ship v1.")
    assert (p.description, p.goal) == ("A board.", "Ship v1.")


def test_update_project_sets_keeps_and_clears(store):
    p = store.update_project("proj", description="What it is", goal="Where it goes")
    assert (p.description, p.goal) == ("What it is", "Where it goes")
    # other edits leave them alone
    p = store.update_project("proj", name="Renamed")
    assert (p.description, p.goal) == ("What it is", "Where it goes")
    # "" clears one field without touching the other
    p = store.update_project("proj", goal="")
    assert (p.description, p.goal) == ("What it is", "")
    assert {x.id: x.description for x in store.list_projects()}["proj"] == "What it is"


def test_migration_v11_adds_description_and_goal(tmp_path):
    db = tmp_path / "v10.db"
    conn = sqlite3.connect(db)
    conn.executescript("""
        CREATE TABLE projects (id TEXT PRIMARY KEY, name TEXT NOT NULL,
            color TEXT NOT NULL DEFAULT '#F10D30', icon TEXT NOT NULL DEFAULT '',
            sort_order INTEGER NOT NULL DEFAULT 0, archived INTEGER NOT NULL DEFAULT 0,
            path TEXT, created_at TEXT NOT NULL,
            auto_merge INTEGER NOT NULL DEFAULT 0, max_workers INTEGER,
            high_priority INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        INSERT INTO meta VALUES ('schema_version', '10'), ('next_id', '1');
        INSERT INTO projects VALUES ('p', 'P', '#000', 'P', 0, 0, NULL,
            '2026-01-01T00:00:00+00:00', 0, NULL, 0);
    """)
    conn.commit()
    conn.close()
    s = Store(db)
    try:
        assert s._conn.execute(
            "SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == "12"
        p = s.get_project("p")
        assert (p.description, p.goal) == ("", "")
        assert s.update_project("p", goal="Grow").goal == "Grow"
    finally:
        s.close()
    s = Store(db)  # reopening is a no-op
    try:
        assert s.get_project("p").goal == "Grow"
    finally:
        s.close()


# ---------------------------------------------------------------------------
# REST
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def client():
    with TestClient(main.app) as c:
        yield c


def test_api_create_and_patch_goal(client):
    r = client.post("/api/projects", json={
        "id": "goalp", "name": "Goal P", "description": "Tracks X.", "goal": "Reach Y.",
    })
    assert r.status_code == 201, r.text
    assert (r.json()["description"], r.json()["goal"]) == ("Tracks X.", "Reach Y.")

    r = client.patch("/api/projects/goalp", json={"goal": "Reach Z."})
    assert r.status_code == 200, r.text
    assert (r.json()["description"], r.json()["goal"]) == ("Tracks X.", "Reach Z.")

    listed = {p["id"]: p for p in client.get("/api/projects").json()["projects"]}
    assert listed["goalp"]["goal"] == "Reach Z."

    # a PATCH without the fields leaves them; "" clears
    assert client.patch("/api/projects/goalp", json={"name": "GP"}).json()["goal"] == "Reach Z."
    r = client.patch("/api/projects/goalp", json={"description": ""})
    assert (r.json()["description"], r.json()["goal"]) == ("", "Reach Z.")


@pytest.mark.parametrize("body", [
    {"goal": "x" * 2001}, {"description": "x" * 4001}, {"goal": 5},
])
def test_api_rejects_bad_goal_fields(client, body):
    if main._store.get_project("goalv") is None:
        main._store.create_project("goalv", "Goal V")
    assert client.patch("/api/projects/goalv", json=body).status_code == 422


def test_api_create_rejects_too_long_goal(client):
    r = client.post("/api/projects", json={"id": "goallong", "name": "L", "goal": "x" * 2001})
    assert r.status_code == 422
    assert main._store.get_project("goallong") is None


# ---------------------------------------------------------------------------
# MCP + agent-facing text
# ---------------------------------------------------------------------------


async def _call(name: str, **args):
    content, _structured = await server.mcp.call_tool(name, args)
    return json.loads(content[0].text)


@pytest.mark.asyncio
async def test_mcp_projects_and_board_show_goal(store, monkeypatch):
    monkeypatch.setattr(server, "_store", store)
    monkeypatch.setenv("KANBAN_PROJECT_ID", "proj")
    store.update_project("proj", description="The kanban itself.", goal="Agents ship alone.")

    projects = await _call("kanban_projects")
    p = {x["id"]: x for x in projects["data"]["projects"]}["proj"]
    assert (p["description"], p["goal"]) == ("The kanban itself.", "Agents ship alone.")

    board = await _call("kanban_board")
    assert board["data"]["project"]["description"] == "The kanban itself."
    assert board["data"]["project"]["goal"] == "Agents ship alone."


def test_create_tool_points_agents_at_the_goal():
    tools = {t.name: t for t in server.mcp._tool_manager.list_tools()}
    assert "goal" in tools["kanban_create"].description


def test_claude_block_tells_agents_to_read_the_goal(tmp_path):
    cm = tmp_path / "CLAUDE.md"
    plan_md.update_claude_md(cm, "proj", "Proj")
    text = cm.read_text(encoding="utf-8")
    assert "goal" in text and "kanban_board" in text
