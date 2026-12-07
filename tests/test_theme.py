"""Colour contrast of the pairs the windows draw (WCAG 2.x relative luminance), and the brand teal's limits."""

import colorsys
import re
from pathlib import Path

import pytest

from dexmart_hmi import theme as t

SRC = Path(__file__).resolve().parents[1] / "src" / "dexmart_hmi"


def _luminance(colour: str) -> float:
    def channel(c: int) -> float:
        s = c / 255
        return s / 12.92 if s <= 0.04045 else ((s + 0.055) / 1.055) ** 2.4

    r, g, b = (channel(int(colour[i : i + 2], 16)) for i in (1, 3, 5))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(fg: str, bg: str) -> float:
    hi, lo = sorted((_luminance(fg), _luminance(bg)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


TEXT_PAIRS = [
    *(
        (t.ON_ACCENT, bg)
        for bg in (t.ACCENT, t.ACCENT_ACTIVE, t.HEADER_BG, t.HEADER_ACTIVE, t.STOP_BG, t.DANGER)
    ),
    *(
        (t.TEXT, bg)
        for bg in (t.BG, t.PANEL, t.STRIPE, t.HOVER, t.SECTION_BG, t.DIFF_BG, t.MATCH_BG, t.PENDING_BG)
    ),
    *((t.ACCENT, bg) for bg in (t.BG, t.PANEL, t.STRIPE)),
    *((t.SECTION_FG, bg) for bg in (t.BG, t.SECTION_BG)),
    *((fg, bg) for fg in (t.OK, t.DANGER) for bg in (t.BG, t.STRIPE)),
    *((fg, bg) for fg in (t.WARN, t.MUTED) for bg in (t.BG, t.PANEL)),
]


@pytest.mark.parametrize(("fg", "bg"), TEXT_PAIRS)
def test_text_is_readable(fg, bg):
    assert contrast(fg, bg) >= 4.5, f"{fg} on {bg}: {contrast(fg, bg):.2f}:1"


@pytest.mark.parametrize(("fg", "bg"), [(t.ACCENT, t.GRID), (t.ACCENT, t.BG)])
def test_slider_handle_and_focus_border_are_visible(fg, bg):
    assert contrast(fg, bg) >= 3, f"{fg} on {bg}: {contrast(fg, bg):.2f}:1"


def test_brand_teal_is_too_light_for_text_so_no_window_writes_in_it():
    assert contrast(t.BRAND_TEAL, t.BG) < 3
    pattern = re.compile(r"\b(fg|foreground|activeforeground)\s*=\s*(theme\.)?BRAND_TEAL\b")
    offenders = [p.name for p in SRC.glob("*.py") if pattern.search(p.read_text(encoding="utf-8"))]
    assert offenders == []


def test_entry_fields_stay_readable_in_every_state_ttk_resolves():
    tk = pytest.importorskip("tkinter")
    from tkinter import ttk

    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    try:
        t.apply(root, "zh_TW")
        style = ttk.Style(root)
        for name in ("TCombobox", "TEntry", "TSpinbox"):
            for state in ([], ["focus"], ["readonly"], ["readonly", "focus"], ["disabled"]):
                fg, bg = style.lookup(name, "foreground", state), style.lookup(name, "fieldbackground", state)
                assert contrast(fg, bg) >= 4.5, f"{name} {state}: {fg} on {bg}"
            for state in (["focus"], ["!focus"]):
                fg, bg = (
                    style.lookup(name, "selectforeground", state),
                    style.lookup(name, "selectbackground", state),
                )
                assert contrast(fg, bg) >= 4.5, f"{name} selection {state}: {fg} on {bg}"
    finally:
        root.destroy()


def test_selected_tab_edge_stands_out_from_the_tab():
    tk = pytest.importorskip("tkinter")
    from tkinter import ttk

    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    try:
        t.apply(root, "zh_TW")
        style = ttk.Style(root)
        edge = style.lookup("TNotebook.Tab", "lightcolor", ["selected"])
        fill = style.lookup("TNotebook.Tab", "background", ["selected"])
        assert contrast(edge, fill) >= 3, f"{edge} on {fill}"
    finally:
        root.destroy()


def test_scrollbar_thumb_and_arrows_stay_visible_when_idle_and_hovered():
    tk = pytest.importorskip("tkinter")
    from tkinter import ttk

    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    try:
        t.apply(root, "zh_TW")
        style = ttk.Style(root)
        trough, arrow = style.lookup("TScrollbar", "troughcolor"), style.lookup("TScrollbar", "arrowcolor")
        for state in ([], ["active"], ["pressed"]):
            thumb = style.lookup("TScrollbar", "background", state)
            assert contrast(thumb, trough) >= 3, f"thumb {state}: {thumb} on {trough}"
            assert contrast(arrow, thumb) >= 3, f"arrow {state}: {arrow} on {thumb}"
    finally:
        root.destroy()


def test_banner_text_uses_the_family_the_theme_picked():
    tk = pytest.importorskip("tkinter")
    from tkinter import font as tkfont

    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    try:
        t.apply(root, "zh_TW")
        if "DejaVu Serif" not in tkfont.families(root):
            pytest.skip("needs a family that is not the fallback")
        tkfont.nametofont("TkHeadingFont").configure(family="DejaVu Serif")
        t.banner(root, root, "0.0.0")
        picked = tkfont.nametofont("TkHeadingFont").actual("family")
        labels = [
            w
            for w in root.winfo_children()[0].winfo_children()
            if isinstance(w, tk.Label) and w.cget("text") in ("HMI", "DEXMART")
        ]
        assert labels
        for label in labels:
            assert tkfont.Font(root, font=label.cget("font")).actual("family") == picked, label.cget("text")
    finally:
        root.destroy()


def _hue(colour: str) -> float:
    return colorsys.rgb_to_hsv(*(int(colour[i : i + 2], 16) / 255 for i in (1, 3, 5)))[0] * 360


def test_accent_teals_keep_the_brand_hue_and_safety_colours_stay_apart():
    brand = _hue(t.BRAND_TEAL)
    for teal in (t.ACCENT, t.ACCENT_ACTIVE, t.SECTION_FG, t.BRAND_TINT):
        assert abs(_hue(teal) - brand) < 3, teal
    for safety in (t.OK, t.WARN, t.DANGER, t.STOP_BG):
        assert min(abs(_hue(safety) - brand), 360 - abs(_hue(safety) - brand)) > 30, safety
