"""Dialog glitches (T-351): live refreshes must not redraw the task or the
statistics dialog with an older answer, or rebuild sections that did not
change; the statistics dialog opens on a loading state, not on an error."""
from __future__ import annotations

import re
from pathlib import Path

STATIC = Path(__file__).resolve().parent.parent / "kanban_ui" / "static"
JS = (STATIC / "app.js").read_text()
CSS = (STATIC / "styles.css").read_text()


def _fn(name: str) -> str:
    """Source of a top-level function, up to the next top-level declaration."""
    m = re.search(rf"^(async )?function {name}\(", JS, re.MULTILINE)
    assert m, f"no function {name}"
    end = re.search(r"^(async function|function|const|let|// ---)", JS[m.end():], re.MULTILINE)
    return JS[m.start(): m.end() + (end.start() if end else len(JS))]


# ---- One name, one function ----

def test_no_top_level_function_is_defined_twice():
    # app.js is a classic script: a second `function renderStats` silently
    # replaced the board's task counter, so every board render redrew the
    # statistics dialog and the topbar count stayed at "—".
    names = re.findall(r"^(?:async )?function (\w+)\(", JS, re.MULTILINE)
    dupes = sorted({n for n in names if names.count(n) > 1})
    assert dupes == [], f"defined twice in app.js: {dupes}"


def test_board_render_updates_the_task_count_not_the_stats_dialog():
    assert JS.count("renderTaskCount(visible, total);") == 2
    assert "function renderTaskCount(visible, total)" in JS
    assert "renderStats(visible, total)" not in JS


# ---- Task dialog: an older answer never redraws over a newer one ----

def test_open_drops_an_answer_superseded_by_a_later_open():
    src = _fn("openTaskModal")
    assert "const seq = ++taskFetchSeq" in src
    assert "taskOpenSeq = seq" in src
    assert "if (seq !== taskOpenSeq) return;" in src
    assert "taskShownSeq = seq" in src


def test_refresh_drops_an_answer_older_than_the_shown_one():
    src = _fn("reloadOpenTask")
    assert "const seq = ++taskFetchSeq" in src
    assert "if (seq < taskOpenSeq || seq < taskShownSeq) return;" in src
    assert "taskShownSeq = seq" in src


# ---- Task dialog: a refresh with nothing new leaves sections alone ----

def test_paint_section_skips_unchanged_data():
    src = _fn("paintSection")
    assert "JSON.stringify" in src
    assert "return;" in src


def test_refresh_paints_sections_only_through_the_change_check():
    src = _fn("reloadOpenTask")
    for direct in ("renderLinks(", "renderImages(", "renderWorker(", "renderHistory("):
        assert direct not in src, f"reloadOpenTask calls {direct} directly"
    assert "paintTaskSections(t)" in src
    sections = _fn("paintTaskSections")
    for name in ('"links"', '"worker"', '"history"'):
        assert f"paintSection({name}" in sections
    assert "paintImages(t)" in sections
    assert 'paintSection("images"' in _fn("paintImages")


def test_open_forgets_the_previous_cards_sections():
    src = _fn("openTaskModal")
    assert "taskPainted = {}" in src
    assert src.index("taskPainted = {}") < src.index("paintTaskSections(t)")


def test_upload_placeholders_go_through_the_change_check():
    # A placeholder drawn directly would leave the section's key stale, and a
    # failed upload's placeholder would never be cleared.
    assert "renderImages(" not in _fn("attachImages")
    assert "paintImages(" in _fn("attachImages")
    assert "state.uploading.get" in _fn("paintImages")


# ---- Task dialog layout ----

def test_approve_group_has_no_divider_above_it():
    m = re.search(r"\.td__group--approve\s*\{([^}]*)\}", CSS)
    assert m, "no .td__group--approve rule"
    assert re.search(r"border-top:\s*0", m.group(1))
    assert re.search(r"padding-top:\s*0", m.group(1))


# ---- Statistics dialog ----

def test_stats_opens_on_loading_not_on_the_error():
    src = _fn("renderStats")
    assert "statsView.failed" in src
    assert "Loading" in src


def test_stats_load_drops_an_older_answer():
    src = _fn("loadStats")
    assert "const seq = ++statsView.seq" in src
    assert "if (seq !== statsView.seq) return;" in src
    assert "statsView.failed = true" in src


def test_stats_redraws_only_what_changed():
    src = _fn("renderStats")
    assert "statsView.options !== options" in src
    assert "body.innerHTML" not in src
    assert src.count("paintStatsBody(") == 2
    assert "if (statsView.html === html) return;" in _fn("paintStatsBody")
