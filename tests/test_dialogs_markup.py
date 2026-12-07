"""Dialog markup: a click outside a dialog you type into must not close it (T-328)."""
from __future__ import annotations

from html.parser import HTMLParser

import pytest
from fastapi.testclient import TestClient

from kanban_ui import main

# Dialogs holding editable fields: an outside click would throw the edits away.
FORM_DIALOGS = ["modal", "new-modal", "proj-modal", "settings-modal"]
# Read-only side panel: closing it on an outside click loses nothing.
OUTSIDE_CLICK_CLOSES = ["agents-modal", "stats-modal"]


class _Backdrops(HTMLParser):
    """Collect each dialog's backdrop attributes, keyed by the dialog's id."""

    def __init__(self):
        super().__init__()
        self.dialog = None
        self.backdrops: dict[str, dict] = {}

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        classes = (a.get("class") or "").split()
        if "modal" in classes and a.get("id"):
            self.dialog = a["id"]
        elif "modal__backdrop" in classes and self.dialog:
            self.backdrops[self.dialog] = a


@pytest.fixture(scope="module")
def backdrops():
    with TestClient(main.app) as c:
        r = c.get("/")
    assert r.status_code == 200
    p = _Backdrops()
    p.feed(r.text)
    return p.backdrops


@pytest.mark.parametrize("dialog", FORM_DIALOGS)
def test_form_dialog_backdrop_does_not_close(backdrops, dialog):
    assert dialog in backdrops, f"#{dialog} has no backdrop"
    closers = [k for k in backdrops[dialog] if k.startswith("data-close")]
    assert closers == [], f"#{dialog} backdrop closes the dialog on click: {closers}"


@pytest.mark.parametrize("dialog", OUTSIDE_CLICK_CLOSES)
def test_read_only_panel_backdrop_still_closes(backdrops, dialog):
    assert any(k.startswith("data-close") for k in backdrops[dialog])


def test_stats_button_and_dialog_present():
    with TestClient(main.app) as c:
        html = c.get("/").text
    assert 'id="btn-stats"' in html
    assert 'id="stats-modal"' in html
    assert 'id="stats-body"' in html
    assert "data-close-stats" in html
