"""GET/PATCH /api/settings and per-project max_workers."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from kanban_ui import main


@pytest.fixture(scope="module")
def client():
    with TestClient(main.app) as c:
        yield c


@pytest.fixture(autouse=True)
def reset_settings():
    yield
    main._store.update_settings(max_workers_total=4, max_workers_per_project=2, max_reviewers=1)


def test_get_settings_defaults(client):
    assert client.get("/api/settings").json() == {
        "max_workers_total": 4, "max_workers_per_project": 2, "max_reviewers": 1}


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
        "max_workers_total": 4, "max_workers_per_project": 2, "max_reviewers": 1}


def test_project_max_workers_patch(client):
    main._store.create_project("mwp", "MWP")
    r = client.patch("/api/projects/mwp", json={"max_workers": 3})
    assert r.status_code == 200 and r.json()["max_workers"] == 3
    assert client.patch("/api/projects/mwp", json={"name": "Renamed"}).json()["max_workers"] == 3
    assert client.patch("/api/projects/mwp", json={"max_workers": None}).json()["max_workers"] is None
    assert client.patch("/api/projects/mwp", json={"max_workers": 0}).status_code == 422
