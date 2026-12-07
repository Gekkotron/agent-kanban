"""Card priority palette (T-332): priority has its own colours, apart from the
theme accent, every level is marked by more than colour, and chip text meets
WCAG AA (4.5:1) on every card surface and sidebar panel."""
from __future__ import annotations

import colorsys
import re
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parent.parent / "kanban_ui" / "static"
CSS = (STATIC / "styles.css").read_text()
JS = (STATIC / "app.js").read_text()

# The light card surfaces: white (Standard), and the bottom of the Cyberpunk
# and Horizon card gradients, the darkest point under the text.
CARD_SURFACES = {"standard": "#FFFFFF", "cyberpunk": "#F0F4FF", "horizon": "#F5EAD4"}
# Sidebar panels in dark mode, where the project ▲ sits.
DARK_PANELS = {"standard": "#102444", "cyberpunk": "#0A0C14", "horizon": "#112230"}
AA = 4.5


def _root_tokens() -> dict[str, str]:
    root = re.search(r"^:root \{(.*?)^\}", CSS, re.DOTALL | re.MULTILINE)
    assert root, "no top-level :root block in styles.css"
    return dict(re.findall(r"(--[\w-]+):\s*([^;]+);", root.group(1)))


TOKENS = _root_tokens()


def _hex(name: str) -> str:
    value = TOKENS[name].strip()
    assert re.fullmatch(r"#[0-9A-Fa-f]{6}", value), f"{name} is not a #RRGGBB colour: {value}"
    return value


def _lum(h: str) -> float:
    c = [int(h[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    c = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in c]
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]


def contrast(a: str, b: str) -> float:
    hi, lo = sorted((_lum(a), _lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def _hue(h: str) -> float:
    r, g, b = (int(h[i : i + 2], 16) / 255 for i in (1, 3, 5))
    return colorsys.rgb_to_hls(r, g, b)[0] * 360


def test_contrast_helper_matches_wcag():
    assert contrast("#000000", "#FFFFFF") == pytest.approx(21.0)
    assert contrast("#777777", "#FFFFFF") == pytest.approx(4.48, abs=0.01)


def test_crit_chip_text_is_readable():
    assert contrast("#FFFFFF", _hex("--prio-crit")) >= AA


@pytest.mark.parametrize("token", ["--prio-crit", "--prio-high", "--prio-low"])
@pytest.mark.parametrize("profile", CARD_SURFACES)
def test_priority_text_is_readable_on_card(token, profile):
    assert contrast(_hex(token), CARD_SURFACES[profile]) >= AA


@pytest.mark.parametrize("fg,bg", [
    ("--prio-high", "--prio-high-soft"),
    ("--prio-crit", "--prio-crit-soft"),
])
def test_tinted_chip_text_is_readable(fg, bg):
    assert contrast(_hex(fg), _hex(bg)) >= AA


@pytest.mark.parametrize("profile", DARK_PANELS)
def test_project_marker_is_readable_on_dark_sidebar(profile):
    assert contrast(_hex("--prio-high-panel"), DARK_PANELS[profile]) >= AA


def test_high_is_orange_and_crit_is_red():
    """Option B ("Heat"): two warm steps, HIGH clearly apart from CRIT."""
    crit, high = _hue(_hex("--prio-crit")), _hue(_hex("--prio-high"))
    assert crit >= 340 or crit <= 10, f"CRIT is not red (hue {crit:.0f})"
    assert 15 <= high <= 35, f"HIGH is not orange (hue {high:.0f})"


def test_priority_rules_do_not_use_the_accent():
    """The accent is pink in Cyberpunk and copper in Horizon: priority must not follow it."""
    prio_rules = re.findall(r"([^{}]*(?:prio|priority)[^{}]*)\{([^}]*)\}", CSS)
    assert prio_rules
    for selector, body in prio_rules:
        assert "var(--red)" not in body, f"{selector.strip()} uses the accent colour"


def test_size_chips_are_neutral():
    assert not re.search(r"\.chip--size-[SML]\s*\{", CSS), "size chips should not be colour-coded"


def test_card_chips_use_the_project_glyphs():
    assert '"▲▲ CRIT"' in JS
    assert '"▲ HIGH"' in JS
    assert '"▼ LOW"' in JS
    assert "chip--prio-${priority}" in JS
    assert 'chip--prio-high">CRIT' not in JS, "CRIT must not reuse the HIGH chip"


def test_each_level_has_its_own_chip_style():
    for level in ("critical", "high", "low"):
        assert re.search(rf"\.chip--prio-{level}\s*\{{", CSS), f"no .chip--prio-{level} rule"
    assert re.search(r"\.card\.is-prio-critical\s*\{", CSS)
    assert 'classList.add("is-prio-critical")' in JS
