"""Every ttk style the theme sets x every widget state: text 4.5:1 and state indicators (press feedback, scrollbar
thumb and arrows, selected tab edge, focus ring) 3:1. Disabled states are exempt (WCAG 1.4.3: inactive controls),
and so are labels in the active state, which a ttk label never enters."""

import itertools

import pytest

from dexmart_hmi import theme as t

LABELS = {"TLabel", "Muted.TLabel", "Desc.TLabel", "Panel.TLabel", "Status.TLabel", "TLabelframe.Label"}
STATES = ["active", "pressed", "focus", "selected", "disabled", "readonly", "!focus"]
STYLES = [
    "TButton",
    "Accent.TButton",
    "TCheckbutton",
    "TRadiobutton",
    "TEntry",
    "TCombobox",
    "TSpinbox",
    "TLabel",
    "Muted.TLabel",
    "Desc.TLabel",
    "Panel.TLabel",
    "Status.TLabel",
    "TLabelframe.Label",
    "TNotebook.Tab",
    "Treeview",
    "Treeview.Heading",
    "TMenubutton",
]
FIELD = {"TEntry", "TCombobox", "TSpinbox"}


def _lum(c: str) -> float:
    def ch(v: int) -> float:
        s = v / 255
        return s / 12.92 if s <= 0.04045 else ((s + 0.055) / 1.055) ** 2.4

    r, g, b = (ch(int(c[i : i + 2], 16)) for i in (1, 3, 5))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


class _Colours:
    def __init__(self, root, style):
        self.root = root
        self.style = style

    def look(self, s, opt, st):
        return self.style.lookup(s, opt, st) or self.style.lookup(".", opt, st)

    def _hex(self, c):
        if not c:
            return None
        r, g, b = self.root.winfo_rgb(c)
        return f"#{r >> 8:02x}{g >> 8:02x}{b >> 8:02x}"

    def ratio(self, a, b):
        a, b = self._hex(a), self._hex(b)
        if not a or not b:
            return None
        hi, lo = sorted((_lum(a), _lum(b)), reverse=True)
        return (hi + 0.05) / (lo + 0.05)

    def press(self, s, st) -> float:
        normal = [x for x in st if x != "pressed"]
        if all(
            self.look(s, o, st) == self.look(s, o, normal) for o in ("lightcolor", "darkcolor", "background")
        ):
            return 1.0  # nothing differs from the unpressed button: no feedback
        bg = self.look(s, "background", st)
        return max(
            self.ratio(self.look(s, "lightcolor", st), bg) or 1,
            self.ratio(self.look(s, "darkcolor", st), bg) or 1,
            self.ratio(bg, self.look(s, "background", normal)) or 1,
        )


def _style_state_pairs(c: _Colours, s: str, st: list[str]) -> dict[str, float | None]:
    key = f"{s} {'+'.join(st) or 'normal'}"
    bg = c.look(s, "fieldbackground" if s in FIELD else "background", st)
    out = {f"text {key}": c.ratio(c.look(s, "foreground", st), bg)}
    if s in FIELD:
        out[f"select {key}"] = c.ratio(c.look(s, "selectforeground", st), c.look(s, "selectbackground", st))
    if s.endswith("TButton") and "pressed" in st:
        out[f"press {key}"] = c.press(s, st)
    return out


def _pairs(root, style) -> dict[str, float | None]:
    c = _Colours(root, style)
    look, ratio = c.look, c.ratio
    combos = [[]] + [list(x) for n in (1, 2) for x in itertools.combinations(STATES, n)]
    out: dict[str, float | None] = {}
    for s in STYLES:
        for st in combos:
            if not ("!focus" in st and "focus" in st):
                out.update(_style_state_pairs(c, s, st))
    for st in ([], ["active"], ["pressed"]):
        thumb = look("TScrollbar", "background", st)
        name = "+".join(st) or "normal"
        out[f"thumb TScrollbar {name}"] = ratio(thumb, look("TScrollbar", "troughcolor", st))
        out[f"arrow TScrollbar {name}"] = ratio(look("TScrollbar", "arrowcolor", st), thumb)
    for scale in ("Horizontal.TScale", "Vertical.TScale"):  # the MIT sliders are horizontal ttk.Scale
        for st in ([], ["active"], ["pressed"]):
            out[f"thumb {scale} {'+'.join(st) or 'normal'}"] = ratio(
                look(scale, "background", st), look(scale, "troughcolor", st)
            )
    out["edge TNotebook.Tab selected"] = ratio(
        look("TNotebook.Tab", "lightcolor", ["selected"]), look("TNotebook.Tab", "background", ["selected"])
    )
    for s in FIELD:
        out[f"focusring {s}"] = ratio(
            look(s, "bordercolor", ["focus"]), look(s, "fieldbackground", ["focus"])
        )
    return out


def test_every_style_state_is_readable():
    tk = pytest.importorskip("tkinter")
    from tkinter import ttk

    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    try:
        t.apply(root, "zh_TW")
        now = _pairs(root, ttk.Style(root))
    finally:
        root.destroy()
    low = []
    for key, value in now.items():
        kind, style_name, states = (key.split(" ", 2) + ["focus"])[:3]
        if "disabled" in states or (style_name in LABELS and "active" in states):
            continue
        need = 4.5 if kind in ("text", "select") else 3.0
        if value is not None and value < need:
            low.append(f"{key}: {value}")
    assert not low, "\n".join(low)


def test_text_selection_keeps_tagged_text_as_readable_as_the_tk_default():
    """A Text tag's foreground outranks the selection's (sel is the lowest tag), so tagged text keeps its colour
    on the selection background: the theme must not pick a selection colour that hides it."""
    tk = pytest.importorskip("tkinter")

    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    try:

        def rgb(c):
            r, g, b = root.winfo_rgb(c)
            return f"#{r >> 8:02x}{g >> 8:02x}{b >> 8:02x}"

        default = rgb(tk.Text(root).cget("selectbackground"))
        t.apply(root, "zh_TW")
        themed = rgb(tk.Text(root).cget("selectbackground"))
    finally:
        root.destroy()

    def ratio(a, b):
        hi, lo = sorted((_lum(a), _lum(b)), reverse=True)
        return (hi + 0.05) / (lo + 0.05)

    for tag_fg in (t.SECTION_FG, t.DANGER):  # pages.py drive-information headings, copy_params.py failed rows
        assert ratio(tag_fg, themed) >= ratio(tag_fg, default) - 0.01, f"{tag_fg} on {themed} (Tk: {default})"
