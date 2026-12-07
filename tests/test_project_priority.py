"""Project priority levels (high / normal / low): store, migration, REST."""
from __future__ import annotations

import sqlite3

import pytest
from fastapi.testclient import TestClient

from kanban_store import Store
from kanban_ui import main

# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------


def test_new_project_is_normal(store):
    p = store.get_project("proj")
    assert p.priority == "normal"
    assert p.to_public()["priority"] == "normal"
    assert "high_priority" not in p.to_public()


def test_update_project_priority(store):
    assert store.update_project("proj", priority="high").priority == "high"
    assert store.update_project("proj", name="X").priority == "high"  # other edits keep it
    assert store.update_project("proj", priority="low").priority == "low"
    assert {p.id: p.priority for p in store.list_projects()}["proj"] == "low"


@pytest.mark.parametrize("bad", ["HIGH", "urgent", "", 1, True])
def test_update_project_rejects_unknown_priority(store, bad):
    with pytest.raises(ValueError):
        store.update_project("proj", priority=bad)
    assert store.get_project("proj").priority == "normal"


# ---------------------------------------------------------------------------
# Migration v11 -> v12
# ---------------------------------------------------------------------------


def _v11_db(path):
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE projects (id TEXT PRIMARY KEY, name TEXT NOT NULL,
            color TEXT NOT NULL DEFAULT '#F10D30', icon TEXT NOT NULL DEFAULT '',
            sort_order INTEGER NOT NULL DEFAULT 0, archived INTEGER NOT NULL DEFAULT 0,
            path TEXT, created_at TEXT NOT NULL,
            auto_merge INTEGER NOT NULL DEFAULT 0, max_workers INTEGER,
            high_priority INTEGER NOT NULL DEFAULT 0,
            description TEXT NOT NULL DEFAULT '', goal TEXT NOT NULL DEFAULT '');
        CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        INSERT INTO meta VALUES ('schema_version', '11'), ('next_id', '1');
        INSERT INTO projects VALUES ('hot', 'Hot', '#000', 'H', 0, 0, NULL,
            '2026-01-01T00:00:00+00:00', 0, NULL, 1, 'd', 'g');
        INSERT INTO projects VALUES ('plain', 'Plain', '#000', 'P', 1, 0, NULL,
            '2026-01-01T00:00:00+00:00', 0, 2, 0, '', '');
    """)
    conn.commit()
    conn.close()


def test_migration_v12_maps_high_priority_switch(tmp_path):
    db = tmp_path / "v11.db"
    _v11_db(db)
    s = Store(db)
    try:
        assert s._schema_version() == 12
        assert s.get_project("hot").priority == "high"
        assert s.get_project("plain").priority == "normal"
        assert (s.get_project("hot").description, s.get_project("hot").goal) == ("d", "g")
        assert s.get_project("plain").max_workers == 2
        # high_priority stays for one release, so a board not yet restarted
        # can still PATCH it; nothing reads it any more.
        cols = {r[1] for r in s._conn.execute("PRAGMA table_info(projects)").fetchall()}
        assert "priority" in cols and "high_priority" in cols
        assert "high_priority" not in s.get_project("hot").to_public()
        s.update_project("plain", priority="low")
    finally:
        s.close()
    s = Store(db)  # reopening is a no-op: nothing is reset
    try:
        assert s.get_project("hot").priority == "high"
        assert s.get_project("plain").priority == "low"
    finally:
        s.close()


def test_migration_v12_redone_after_interrupted_run(tmp_path):
    """A run that added the column but died before the mapping (version
    still 11) maps the switch on the next open."""
    db = tmp_path / "v11.db"
    _v11_db(db)
    conn = sqlite3.connect(db)
    conn.execute("ALTER TABLE projects ADD COLUMN priority TEXT NOT NULL DEFAULT 'normal'")
    conn.commit()
    conn.close()
    s = Store(db)
    try:
        assert s._schema_version() == 12
        assert s.get_project("hot").priority == "high"
        assert s.get_project("plain").priority == "normal"
    finally:
        s.close()


def test_old_board_can_still_write_high_priority_after_v12(tmp_path):
    """A board process on the pre-v12 code writes high_priority on every
    project PATCH; the migrated database must still accept it."""
    db = tmp_path / "v11.db"
    _v11_db(db)
    Store(db).close()
    conn = sqlite3.connect(db)
    conn.execute("UPDATE projects SET high_priority=0 WHERE id='hot'")
    conn.commit()
    conn.close()
    s = Store(db)  # the old write is ignored: priority is the source of truth
    try:
        assert s.get_project("hot").priority == "high"
    finally:
        s.close()


def test_fresh_database_has_priority_column(tmp_path):
    s = Store(tmp_path / "fresh.db")
    try:
        cols = {r[1] for r in s._conn.execute("PRAGMA table_info(projects)").fetchall()}
        assert "priority" in cols
        assert s._schema_version() == 12
    finally:
        s.close()


# ---------------------------------------------------------------------------
# REST
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def client():
    with TestClient(main.app) as c:
        yield c


def _get(client, pid):
    return next(p for p in client.get("/api/projects").json()["projects"] if p["id"] == pid)


def test_patch_priority_round_trip(client):
    main._store.create_project("prio-a", "Prio A")
    assert _get(client, "prio-a")["priority"] == "normal"
    for level in ("high", "low", "normal"):
        r = client.patch("/api/projects/prio-a", json={"priority": level})
        assert r.status_code == 200 and r.json()["priority"] == level
        assert _get(client, "prio-a")["priority"] == level
    client.patch("/api/projects/prio-a", json={"priority": "high"})
    assert client.patch("/api/projects/prio-a", json={"name": "Renamed"}).json()["priority"] == "high"
    assert "high_priority" not in _get(client, "prio-a")


@pytest.mark.parametrize("bad", ["HIGH", "urgent", "", None, 1, True])
def test_patch_priority_rejects_other_values(client, bad):
    if main._store.get_project("prio-b") is None:
        main._store.create_project("prio-b", "Prio B")
    r = client.patch("/api/projects/prio-b", json={"priority": bad})
    assert r.status_code == 422
    assert _get(client, "prio-b")["priority"] == "normal"
