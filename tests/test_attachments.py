"""Images attached to cards (T-323): store, REST API and MCP."""
from __future__ import annotations

import base64
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from kanban_store import Store
from kanban_store.store import (
    ATTACHMENT_MAX_BYTES,
    ATTACHMENT_MAX_PER_TASK,
    AttachmentTooLarge,
    sniff_image,
)
from kanban_ui import main

# 1x1 transparent PNG
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 32
GIF = b"GIF89a" + b"\x00" * 32
WEBP = b"RIFF\x24\x00\x00\x00WEBPVP8 " + b"\x00" * 32


def _task(store: Store) -> str:
    return store.create_task("With images", project_id="proj").id


# ----------------------------------------------------------------- store


@pytest.mark.parametrize(
    "data,mime",
    [(PNG, "image/png"), (JPEG, "image/jpeg"), (GIF, "image/gif"), (WEBP, "image/webp")],
)
def test_sniff_image_recognises_supported_types(data, mime):
    assert sniff_image(data)[0] == mime


@pytest.mark.parametrize(
    "data",
    [b"", b"hello", b"<svg xmlns='http://www.w3.org/2000/svg'></svg>", b"RIFF\x00\x00\x00\x00WAVE"],
)
def test_sniff_image_rejects_other_content(data):
    assert sniff_image(data) is None


def test_attachments_dir_sits_next_to_the_database(tmp_path, monkeypatch):
    monkeypatch.delenv("KANBAN_ATTACHMENTS_DIR", raising=False)
    s = Store(tmp_path / "db" / "tasks.db")
    assert s.attachments_dir == tmp_path / "db" / "kanban_data" / "attachments"
    s.close()


def test_attachments_dir_env_override(tmp_path, monkeypatch):
    monkeypatch.setenv("KANBAN_ATTACHMENTS_DIR", str(tmp_path / "imgs"))
    s = Store(tmp_path / "tasks.db")
    assert s.attachments_dir == tmp_path / "imgs"
    s.close()


def test_add_attachment_stores_file_and_metadata(store):
    tid = _task(store)
    att = store.add_attachment(tid, PNG, filename="shot.png", actor="user")
    assert att["filename"] == "shot.png"
    assert att["mime"] == "image/png"
    assert att["size"] == len(PNG)
    assert att["url"] == f"/api/tasks/{tid}/attachments/{att['id']}"
    path = Path(att["path"])
    assert path.is_absolute() and path.read_bytes() == PNG
    assert path.parent == store.attachments_dir / tid
    assert path.suffix == ".png"

    t = store.get_task(tid)
    assert [a["id"] for a in t.attachments] == [att["id"]]
    last = t.history[-1]
    assert (last.action, last.actor, last.comment) == ("attach", "user", "shot.png")


def test_attachments_are_listed_on_the_board_in_upload_order(store):
    tid = _task(store)
    a = store.add_attachment(tid, PNG, filename="a.png")
    b = store.add_attachment(tid, GIF, filename="b.gif")
    (t,) = [t for t in store.list_tasks(project_id="proj") if t.id == tid]
    assert [x["id"] for x in t.attachments] == [a["id"], b["id"]]


def test_add_attachment_uses_detected_type_not_the_name(store):
    tid = _task(store)
    att = store.add_attachment(tid, JPEG, filename="looks-like.png")
    assert att["mime"] == "image/jpeg"
    assert att["path"].endswith(".jpg")


def test_add_attachment_cleans_the_filename(store):
    tid = _task(store)
    att = store.add_attachment(tid, PNG, filename="../../etc/pass\x00wd.png")
    assert att["filename"] == "passwd.png"
    assert store.add_attachment(tid, PNG, filename=None)["filename"] == "image.png"
    assert store.add_attachment(tid, PNG, filename="   ")["filename"] == "image.png"


def test_add_attachment_rejects_non_images(store):
    tid = _task(store)
    with pytest.raises(ValueError, match="PNG, JPEG, GIF or WebP"):
        store.add_attachment(tid, b"<svg/>", filename="x.svg")
    assert store.get_task(tid).attachments == []


def test_add_attachment_rejects_too_large(store):
    tid = _task(store)
    with pytest.raises(AttachmentTooLarge):
        store.add_attachment(tid, PNG + b"\x00" * ATTACHMENT_MAX_BYTES, filename="big.png")


def test_add_attachment_caps_images_per_card(store):
    tid = _task(store)
    for _ in range(ATTACHMENT_MAX_PER_TASK):
        store.add_attachment(tid, PNG)
    with pytest.raises(ValueError, match=str(ATTACHMENT_MAX_PER_TASK)):
        store.add_attachment(tid, PNG)


def test_add_attachment_unknown_task_is_keyerror(store):
    with pytest.raises(KeyError):
        store.add_attachment("T-999", PNG)


def test_delete_attachment_removes_file_row_and_logs(store):
    tid = _task(store)
    att = store.add_attachment(tid, PNG, filename="gone.png")
    assert store.delete_attachment(tid, att["id"], actor="user") is True
    assert not Path(att["path"]).exists()
    t = store.get_task(tid)
    assert t.attachments == []
    assert (t.history[-1].action, t.history[-1].comment) == ("detach", "gone.png")
    assert store.delete_attachment(tid, att["id"]) is False


def test_get_attachment_checks_the_task(store):
    tid = _task(store)
    other = _task(store)
    att = store.add_attachment(tid, PNG)
    meta, path = store.get_attachment(tid, att["id"])
    assert meta["mime"] == "image/png" and path.read_bytes() == PNG
    assert store.get_attachment(other, att["id"]) is None
    assert store.get_attachment(tid, "nope") is None


def test_migration_adds_attachments_table(tmp_path):
    s = Store(tmp_path / "tasks.db")
    assert s._schema_version() >= 9
    cols = {r[1] for r in s._conn.execute("PRAGMA table_info(task_attachments)")}
    assert {"id", "task_id", "filename", "mime", "size", "created_at", "actor"} <= cols
    s.close()


# ------------------------------------------------------------------- API


@pytest.fixture
def client():
    with TestClient(main.app) as c:
        yield c


def _new(client) -> str:
    r = client.post("/api/tasks", json={"title": "img card"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _upload(client, tid, data=PNG, ctype="image/png", name="shot.png", **headers):
    return client.post(
        f"/api/tasks/{tid}/attachments",
        params={"filename": name},
        content=data,
        headers={"Content-Type": ctype, **headers},
    )


def test_api_upload_serve_and_delete(client):
    tid = _new(client)
    r = _upload(client, tid, **{"X-Kanban-Actor": "claude:T-1"})
    assert r.status_code == 201, r.text
    att = r.json()
    assert att["filename"] == "shot.png" and att["mime"] == "image/png"

    task = client.get(f"/api/tasks/{tid}").json()
    assert [a["id"] for a in task["attachments"]] == [att["id"]]
    assert task["history"][-1]["actor"] == "claude:T-1"

    img = client.get(att["url"])
    assert img.status_code == 200
    assert img.content == PNG
    assert img.headers["content-type"] == "image/png"
    assert img.headers["x-content-type-options"] == "nosniff"

    board = client.get("/api/board").json()
    card = next(c for col in board["tasks"].values() for c in col if c["id"] == tid)
    assert card["attachments"] == 1

    assert client.delete(att["url"]).status_code == 200
    assert client.get(att["url"]).status_code == 404
    assert client.delete(att["url"]).status_code == 404


def test_api_rejects_non_image(client):
    tid = _new(client)
    r = _upload(client, tid, data=b"<svg/>", ctype="image/svg+xml", name="x.svg")
    assert r.status_code == 400
    assert "PNG" in r.json()["detail"]


def test_api_rejects_too_large(client):
    tid = _new(client)
    r = _upload(client, tid, data=PNG + b"\x00" * ATTACHMENT_MAX_BYTES)
    assert r.status_code == 413


def test_api_unknown_task_is_404(client):
    assert _upload(client, "T-99999").status_code == 404
    assert client.get("/api/tasks/T-99999/attachments/abc").status_code == 404


def test_api_attachment_of_another_task_is_404(client):
    a, b = _new(client), _new(client)
    att = _upload(client, a).json()
    assert client.get(f"/api/tasks/{b}/attachments/{att['id']}").status_code == 404
    assert client.delete(f"/api/tasks/{b}/attachments/{att['id']}").status_code == 404


# ------------------------------------------------------------------- MCP


def test_mcp_kanban_get_lists_attachment_paths(tmp_path, monkeypatch):
    from kanban_mcp import server

    s = Store(tmp_path / "tasks.db")
    s.create_project("proj", "Proj")
    tid = s.create_task("mcp images", project_id="proj").id
    att = s.add_attachment(tid, PNG, filename="bug.png")
    monkeypatch.setattr(server, "_get_store", lambda: s)
    out = server.kanban_get(tid)
    data = out.get("data", out)
    (a,) = data["attachments"]
    assert a["path"] == att["path"] and a["filename"] == "bug.png"
    s.close()
