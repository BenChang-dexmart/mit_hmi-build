"""Look and feel: fonts per language, ttk styles, colours, and the small helpers every window uses."""

import json
import os
import sys
import tkinter as tk
from functools import lru_cache
from pathlib import Path
from tkinter import font as tkfont
from tkinter import messagebox, ttk

BITRATES = (1_000_000, 500_000, 250_000, 125_000, 100_000)


def sdo_timeout(value) -> float:
    """Seconds, 0.05..10 (nan or 1e9 blocked the worker on the first SDO). ValueError otherwise."""
    seconds = float(value)
    if not 0.05 <= seconds <= 10:  # also false for nan
        raise ValueError(f"SDO timeout {value} s outside 0.05..10")
    return seconds


MONITOR_MS = 50
MONITOR_MIN_MS = 20
MONITOR_MOTION_MS = 100  # the shortest wait while App.motion_active() (motor driven, Net IO on, stopping)


def monitor_ms(value) -> int:
    ms = int(str(value).strip())
    if not MONITOR_MIN_MS <= ms <= 5000:
        raise ValueError(f"monitor interval {value} ms outside {MONITOR_MIN_MS}..5000")
    return ms


BAUDS = (230400, 115200, 57600, 38400, 19200, 9600)


def baud(value) -> int:
    """UART baud rate: any whole number 1200..4000000 (A_HMI takes free text; 115200 is its default)."""
    rate = int(str(value).strip())
    if not 1200 <= rate <= 4_000_000:
        raise ValueError(f"baud rate {value} outside 1200..4000000")
    return rate


def slave(value) -> int:
    """Modbus slave id 1..255 (A_HMI: 255 with RS485, 17 without)."""
    sid = int(str(value).strip())
    if not 1 <= sid <= 255:
        raise ValueError(f"slave id {value} outside 1..255")
    return sid


def bitrate(value) -> int:
    """One of BITRATES. ValueError otherwise."""
    rate = int(value)
    if rate not in BITRATES:
        raise ValueError(f"bitrate {value} not in {', '.join(map(str, BITRATES))}")
    return rate


# company visual guideline (2026-12): teal #00B4A0 and black on white, thin teal rules. Every teal below keeps
# the brand hue (173°); tests/test_theme.py checks the contrast of each pair the windows draw.
BRAND_TEAL = "#00b4a0"  # rules, marks and the banner gradient only: 2.6:1 on white is too light for text
BRAND_TINT = "#9fe1d9"  # the banner gradient's teal end (guideline slide 4)
ACCENT = "#00796b"  # teal dark enough to carry white text
ACCENT_ACTIVE = "#005f54"
ON_ACCENT = "#ffffff"
TEXT = "#1a1a1a"
OK = "#1a7f37"
WARN = "#9a6700"
DANGER = "#cf222e"
STOP_BG = "#8c0000"
MUTED = "#707070"
BG = "#ffffff"
PANEL = "#f6f8f8"  # WARN and MUTED status text stay above 4.5:1 on it
HOVER = "#e3ecea"
GRID = "#e6ebea"
BORDER = "#d3d8d7"
STRIPE = "#f5f7f7"
THUMB = "#718884"  # scrollbar handles: 3:1 on GRID, and the TEXT arrows 3:1 on both
THUMB_ACTIVE = "#647b77"
SECTION_BG = "#e0f4f1"
SECTION_FG = "#00594f"
HEADER_BG = "#2b2b2b"  # table headings
HEADER_ACTIVE = "#3a3a3a"
BANNER_BG = "#ffffff"  # the window's top bar: the company logo is printed for white
DIFF_BG = "#fff8c5"
MATCH_BG = "#ffd8b1"
PENDING_BG = "#fff3b0"

_FONTS = {  # first installed family wins; the guideline's 思源黑體 first. Tk knows normal and bold only, so the
    # guideline's Medium sub-headings fall back to bold, and no Light family is listed (numbers stay legible).
    "zh_TW": [
        "Source Han Sans TC",
        "思源黑體 TC",
        "思源黑體",
        "Noto Sans CJK TC",
        "Microsoft JhengHei UI",
        "Microsoft JhengHei",
        "PingFang TC",
        "WenQuanYi Micro Hei",
        "Droid Sans Fallback",
    ],
    "en": [],  # CJK family: parameter texts stay Chinese and per-glyph fallback in a Latin font is slow
}
_MONO = [
    "Cascadia Mono",
    "Consolas",
    "Ubuntu Mono",
    "DejaVu Sans Mono",
    "Noto Sans Mono CJK TC",
    "Courier New",
]


def _pick(root, names):
    available = set(tkfont.families(root))
    return next((n for n in names if n in available), None)


def apply(root, lang: str) -> dict:
    """Set the named Tk fonts and ttk styles for `lang`. Returns {'mono': family}."""
    family = _pick(root, _FONTS.get(lang, []) + _FONTS["zh_TW"])  # CJK fallback: parameter texts are Chinese
    size = 10
    for name in (
        "TkDefaultFont",
        "TkTextFont",
        "TkMenuFont",
        "TkHeadingFont",
        "TkCaptionFont",
        "TkTooltipFont",
    ):
        f = tkfont.nametofont(name)
        want = {"family": family or f.actual("family"), "size": size}
        if {
            k: f.cget(k) for k in want
        } != want:  # a named-font change re-lays out every widget: skip if equal
            f.configure(**want)
    if tkfont.nametofont("TkHeadingFont").cget("weight") != "bold":
        tkfont.nametofont("TkHeadingFont").configure(weight="bold")
    mono = _pick(root, _MONO) or "TkFixedFont"
    style = ttk.Style(root)
    if "clam" in style.theme_names():
        style.theme_use("clam")
    root.configure(background=BG)
    # clam's beige bevels, grey troughs and blue selection replaced by the brand's neutrals and teal
    style.configure(
        ".",
        background=BG,
        foreground=TEXT,
        bordercolor=BORDER,
        lightcolor=BG,
        darkcolor=BG,
        troughcolor=GRID,
        arrowcolor=TEXT,
        fieldbackground=BG,
        selectbackground=ACCENT,
        selectforeground=ON_ACCENT,
        insertcolor=TEXT,
    )
    style.map(".", bordercolor=[("focus", ACCENT)])
    style.configure(
        "TScrollbar", background=THUMB, bordercolor=THUMB, troughcolor=GRID, arrowcolor=TEXT, gripcount=0
    )
    style.map("TScrollbar", background=[("pressed", THUMB_ACTIVE), ("active", THUMB_ACTIVE)])
    style.configure("TScale", background=ACCENT, bordercolor=BORDER, troughcolor=GRID, gripcount=0)
    style.map("TScale", background=[("pressed", ACCENT_ACTIVE), ("active", ACCENT_ACTIVE)])
    for name in ("TEntry", "TCombobox", "TSpinbox"):
        style.map(  # clam maps these per style, so the "." focus border does not reach them
            name,
            fieldbackground=[("disabled", PANEL), ("readonly", BG)],
            foreground=[("disabled", MUTED)],  # clam: #999999, 2.7:1 on PANEL
            selectbackground=[("!focus", ACCENT)],  # clam: white on grey once the field loses focus
            selectforeground=[("!focus", ON_ACCENT)],
            bordercolor=[("focus", ACCENT)],
            lightcolor=[("focus", BG)],  # clam: a blue inner line
            background=[("active", HOVER)],
        )
    style.map(  # clam writes a focused read-only box in white: keep its filled look, in brand teal
        "TCombobox",
        fieldbackground=[("readonly", "focus", ACCENT), ("disabled", PANEL), ("readonly", BG)],
        foreground=[("readonly", "focus", ON_ACCENT), ("disabled", MUTED)],
    )
    style.configure("TCombobox", background=BG)
    style.configure("TSpinbox", background=BG)
    for name in ("TCheckbutton", "TRadiobutton"):
        style.configure(name, background=BG, indicatorbackground=BG, indicatorforeground=ACCENT)
        style.map(
            name,
            background=[("active", BG)],
            indicatorbackground=[("disabled", PANEL), ("pressed", HOVER)],
            upperbordercolor=[("focus", ACCENT)],
        )
    for option, value in (
        ("*Listbox.selectBackground", ACCENT),
        ("*Listbox.selectForeground", ON_ACCENT),  # no Text: its tag colours outrank sel and vanish on teal
        ("*Menu.activeBackground", ACCENT),
        ("*Menu.activeForeground", ON_ACCENT),
    ):
        root.option_add(option, value)
    style.configure("TFrame", background=BG)
    style.configure("Panel.TFrame", background=PANEL)
    style.configure("TLabel", background=BG)
    style.configure("Panel.TLabel", background=PANEL)
    style.configure("Muted.TLabel", background=BG, foreground=MUTED)
    style.configure("Desc.TLabel", background=PANEL, foreground=TEXT, padding=(8, 6))
    style.configure("TLabelframe", background=BG, bordercolor=BORDER)
    style.configure("TLabelframe.Label", background=BG, foreground=SECTION_FG, font=("TkHeadingFont",))
    style.configure("TNotebook", background=BG, borderwidth=0, tabmargins=(4, 4, 0, 0))
    # every tab the same size: clam enlarges the selected one (padding/expand); a negative width is a
    # minimum, so short labels even out and a longer one is not cut off
    style.configure(
        "TNotebook.Tab", padding=(16, 6), width=-12, anchor="center", background=PANEL, bordercolor=BORDER
    )
    style.map(
        "TNotebook.Tab",
        background=[("selected", BG), ("active", HOVER)],
        foreground=[("selected", ACCENT)],
        lightcolor=[("selected", ACCENT)],  # the selected tab's teal top edge; BRAND_TEAL is 2.6:1 on BG
        padding=[("selected", (16, 6))],
        expand=[("selected", (0, 0, 0, 0))],
    )
    style.configure("Treeview", rowheight=26, background=BG, fieldbackground=BG, bordercolor=BORDER)
    style.map("Treeview", background=[("selected", ACCENT)], foreground=[("selected", ON_ACCENT)])
    style.configure(
        "Treeview.Heading",
        background=HEADER_BG,
        foreground=ON_ACCENT,
        relief="flat",
        padding=(6, 4),
        bordercolor=BORDER,
    )
    style.map("Treeview.Heading", background=[("active", HEADER_ACTIVE)])
    style.configure(
        "TButton", padding=(10, 4), background=PANEL, bordercolor=BORDER, lightcolor=PANEL, darkcolor=PANEL
    )
    style.map(
        "TButton",
        background=[("active", HOVER)],
        lightcolor=[("pressed", ACCENT), ("active", HOVER)],  # a teal bevel shows the press
        darkcolor=[("pressed", ACCENT), ("active", HOVER)],
    )
    style.configure(
        "Accent.TButton",
        background=ACCENT,
        foreground=ON_ACCENT,
        bordercolor=ACCENT_ACTIVE,
        lightcolor=ACCENT,
        darkcolor=ACCENT,
    )
    style.map(
        "Accent.TButton",
        background=[("active", ACCENT_ACTIVE)],
        lightcolor=[("pressed", SECTION_BG), ("active", ACCENT_ACTIVE)],  # a light bevel shows the press
        darkcolor=[("pressed", SECTION_BG), ("active", ACCENT_ACTIVE)],
    )
    style.configure("Status.TFrame", background=PANEL)
    style.configure("Status.TLabel", background=PANEL, foreground=MUTED)
    return {"mono": mono, "family": family}


def logo(root, font) -> tk.PhotoImage | None:
    """The company logo for the top bar, about as tall as one line of `font` (the 56 px image on
    scaled screens). None when it cannot be loaded, so the caller shows the name as text."""
    tall = tkfont.Font(root, font=font).metrics("linespace") >= 42
    path = Path(__file__).with_name("assets") / f"logo-{56 if tall else 28}.png"
    try:
        return tk.PhotoImage(master=root, file=str(path))
    except (tk.TclError, OSError):
        return None


def _blend(a: str, b: str, t: float) -> str:
    """The colour t of the way from a to b, both '#rrggbb'."""
    pa, pb = (tuple(int(c[i : i + 2], 16) for i in (1, 3, 5)) for c in (a, b))
    return "#" + "".join(f"{round(x + (y - x) * t):02x}" for x, y in zip(pa, pb, strict=True))


def banner(root, parent, version: str) -> tuple[tk.Label, tk.PhotoImage | None]:
    """The top bar: the logo on white with the guideline's clear space (slide 3: 5.5x above and below, 7.5x at
    the sides, x = wordmark width / 52), the guideline slides' white-to-teal fade at the left edge, the product
    name, the version, and a thin teal rule under the bar. Returns the logo label and its image (None: the name
    is shown as text)."""
    brand = (tkfont.nametofont("TkHeadingFont").actual("family"), 15, "bold")  # a family, not the named font
    header = tk.Frame(parent, bg=BANNER_BG)  # height follows the font, so scaling never clips it
    header.pack(side="top", fill="x")
    image = logo(root, brand)
    x = (image.width() if image is not None else tkfont.Font(root, font=brand).measure("DEXMART")) / 52
    side, above = round(7.5 * x), round(5.5 * x)
    width = round(28 * x)
    fade = tk.Canvas(header, width=width, height=1, bg=BANNER_BG, highlightthickness=0, bd=0)
    fade.pack(side="left", fill="y")
    for i in range(width):
        fade.create_line(i, 0, i, 4000, fill=_blend(BRAND_TINT, BANNER_BG, i / width))
    if image is not None:
        label = tk.Label(header, image=image, bg=BANNER_BG)
    else:
        label = tk.Label(header, text="DEXMART", bg=BANNER_BG, fg=TEXT, font=brand)
    label.pack(side="left", padx=(side, 0), pady=above)
    tk.Label(header, text="HMI", bg=BANNER_BG, fg=ACCENT, font=brand).pack(side="left", padx=(side, 0))
    tk.Label(header, text=version, bg=BANNER_BG, fg=MUTED).pack(side="right", padx=side)
    tk.Frame(parent, bg=BRAND_TEAL, height=2).pack(side="top", fill="x")
    return label, image


def window_icons(root) -> list[tk.PhotoImage]:
    assets = Path(__file__).with_name("assets")
    try:
        return [tk.PhotoImage(master=root, file=str(assets / f"icon-{size}.png")) for size in (32, 256)]
    except (tk.TclError, OSError):
        return []


def em(n: float) -> int:
    """Width of n CJK characters of the default font, in pixels. Wrap widths use it so lines break at the
    same text whatever the font size or screen scaling (a fixed pixel width breaks early when the font grows)."""
    return round(n * tkfont.nametofont("TkDefaultFont").measure("字"))


def cancel_timers_before_exit(root) -> None:
    """Only for a whole Tk interpreter at exit. A widget destroy deletes its Python
    commands, but Tcl timers referencing them may still fire in a later mainloop."""
    for timer in root.tk.splitlist(root.tk.call("after", "info")):
        root.tk.call("after", "cancel", timer)


def modal(win, master):
    """transient + grab once the window is mapped (grab_set on an unmapped window raises 'not viewable')."""
    win.transient(master)
    try:
        win.wait_visibility()
        win.grab_set()
    except tk.TclError:
        pass  # another grab is active; the dialog still works, just not modal
    win.focus_set()


class ShownToplevel(tk.Toplevel):
    """shown: deiconified and not withdrawn since; a plain attribute the worker thread reads (no Tk call)."""

    shown = False

    def deiconify(self) -> None:
        self.shown = True
        super().deiconify()

    def withdraw(self) -> None:
        self.shown = False
        super().withdraw()


def keep_content_size(win) -> None:
    """The window can grow but not shrink below its content (capped at the screen), so widgets never overlap
    or get cut off; a window smaller than that is enlarged."""
    win.update_idletasks()
    w = min(win.winfo_reqwidth(), win.winfo_screenwidth())
    h = min(win.winfo_reqheight(), win.winfo_screenheight() - 60)
    win.minsize(w, h)
    if win.winfo_ismapped() and (win.winfo_width() < w or win.winfo_height() < h):
        win.geometry(f"{max(win.winfo_width(), w)}x{max(win.winfo_height(), h)}")


def center(win, master):
    win.update_idletasks()
    x = master.winfo_rootx() + (master.winfo_width() - win.winfo_reqwidth()) // 2
    y = master.winfo_rooty() + (master.winfo_height() - win.winfo_reqheight()) // 3
    win.geometry(f"+{max(0, x)}+{max(0, y)}")


def _when_idle(widget, call) -> str:
    """Run call once Tk is idle. The root window owns the Tcl command: one owned by `widget` is deleted with it,
    and Tk then reports "invalid command name" for a window closed before the idle time. call checks
    winfo_exists itself."""
    return widget.nametowidget(".").after_idle(call)


def _fit_text_columns(tree: ttk.Treeview, keys: list[str], titles: dict[str, str]) -> None:
    """Keep the text columns as wide as their longest text; the last one also takes the room left in the
    window. ttk cuts a stretch column to the window, so the horizontal scrollbar never reached the end of a
    long description (user 2026-11-17)."""
    font = tkfont.nametofont("TkDefaultFont")
    measure = lru_cache(maxsize=1024)(font.measure)
    order = list(tree["columns"])
    need: dict[str, int] = {}
    pending = []

    def fit(_event=None):
        pending.clear()
        if not tree.winfo_exists():
            return
        if not need:
            rows = [tree.item(i, "values") for i in tree.get_children()]
            for k in keys:
                j = order.index(k)
                texts = [titles[k], *(str(r[j]) for r in rows if j < len(r))]
                need[k] = max(measure(t) for t in texts) + 24
        room = tree.winfo_width() - sum(tree.column(c, "width") for c in order if c not in keys)
        for k in keys[:-1]:
            if tree.column(k, "width") != need[k]:
                tree.column(k, width=need[k])
            room -= need[k]
        width = max(need[keys[-1]], room)
        if tree.column(keys[-1], "width") != width:
            tree.column(keys[-1], width=width)

    def watch(name):
        method = getattr(tree, name)

        def call(*args, **kwargs):
            result = method(*args, **kwargs)
            if name in ("insert", "delete") or kwargs.get("values") is not None or len(args) > 2:
                need.clear()  # measured again once, after the caller has filled its rows
                if not pending:
                    pending.append(_when_idle(tree, fit))
            return result

        setattr(tree, name, call)

    for name in ("insert", "delete", "item", "set"):
        watch(name)
    tree.bind("<Configure>", fit, add="+")


def _table(parent, columns: list[tuple[str, str, int, bool]], height: int) -> tuple[ttk.Frame, ttk.Treeview]:
    frame = ttk.Frame(parent)
    tree = ttk.Treeview(frame, columns=[c[0] for c in columns], show="headings", height=height)
    for key, title, width, _text in columns:
        tree.heading(key, text=title, anchor="w")
        tree.column(key, width=width, minwidth=40, anchor="w", stretch=False)
    ys = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
    xs = ttk.Scrollbar(frame, orient="horizontal", command=tree.xview)
    tree.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
    tree.grid(row=0, column=0, sticky="nsew")
    ys.grid(row=0, column=1, sticky="ns")
    xs.grid(row=1, column=0, sticky="ew")
    frame.rowconfigure(0, weight=1)
    frame.columnconfigure(0, weight=1)
    # a tag configured earlier wins over a later one whatever the order in an item's tags (measured, Tk 8.6.17)
    tree.tag_configure("match", background=MATCH_BG)
    tree.tag_configure("section", background=SECTION_BG, foreground=SECTION_FG, font=("TkHeadingFont",))
    tree.tag_configure("odd", background=STRIPE)
    tree.tag_configure("diff", background=DIFF_BG)
    tree.tag_configure("link", foreground=ACCENT)
    text = [c[0] for c in columns if c[3]]
    if text:
        _fit_text_columns(tree, text, {c[0]: c[1] for c in columns})
    return frame, tree


def table(parent, columns: list[tuple[str, str, int, bool]], height: int = 20) -> ttk.Treeview:
    """Treeview with vertical and horizontal scrollbars. columns: (key, title, width, text): a text column is
    sized to its longest text (_fit_text_columns), the others keep width."""
    frame, tree = _table(parent, columns, height)
    tree.frame = frame
    return tree


def tree_table(
    parent, title: str, columns: list[tuple[str, str, int, bool]], height: int = 20
) -> tuple[ttk.Frame, ttk.Treeview]:
    """table() with the tree column (#0, headed `title`) in front: rows can hold rows, and one that does has a
    boxed + or − (clam draws a small triangle there). Returns the frame to place and the tree."""
    frame, tree = _table(parent, columns, height)
    style = ttk.Style(tree)
    if "Plus.indicator" not in style.element_names():
        size = max(11, tkfont.nametofont("TkDefaultFont").metrics("linespace") // 2) | 1
        mid = size // 2
        left = 3  # clear pixels left and right of the box keep it off the cell edge and the text
        # images made by name belong to the interpreter: no Python object has to be kept alive for them
        for name in ("Plus.plus", "Plus.minus", "Plus.none"):
            tree.tk.call("image", "create", "photo", name, "-width", size + 10, "-height", size)
        for name in ("Plus.plus", "Plus.minus"):
            tree.tk.call(name, "put", MUTED, "-to", left, 0, left + size, size)
            tree.tk.call(name, "put", BG, "-to", left + 1, 1, left + size - 1, size - 1)
            tree.tk.call(name, "put", TEXT, "-to", left + 2, mid, left + size - 2, mid + 1)
        tree.tk.call("Plus.plus", "put", TEXT, "-to", left + mid, 2, left + mid + 1, size - 2)
        # ttk item states: user1 = open, user2 = no rows under it
        style.element_create(
            "Plus.indicator", "image", "Plus.plus", ("user2", "Plus.none"), ("user1", "Plus.minus"), sticky=""
        )

    def swap(layout):
        return [
            (
                "Plus.indicator" if name == "Treeitem.indicator" else name,
                {**options, "children": swap(options["children"])} if "children" in options else options,
            )
            for name, options in layout
        ]

    style.layout("Plus.Treeview.Item", swap(style.layout("Treeview.Item")))
    tree.configure(style="Plus.Treeview", show="tree headings")
    tree.heading("#0", text=title, anchor="w")
    return frame, tree


# settings file: language, last connection
def _settings_path() -> Path:
    base = os.environ.get("APPDATA") if sys.platform == "win32" else os.environ.get("XDG_CONFIG_HOME")
    return Path(base or Path.home() / ".config") / "dexmart_hmi" / "settings.json"


def instance_lock():
    """Takes <settings folder>/hmi.lock for the life of the process. False: another HMI holds it (two programs on
    one motor disturb each other's stops and the MIT watchdog). Anything else, an unusable folder included, is
    truthy: no warning without a reason. Keep the returned file open."""
    try:
        path = _settings_path().with_name("hmi.lock")
        path.parent.mkdir(parents=True, exist_ok=True)
        f = open(path, "a+")
    except OSError:
        return True
    try:
        if sys.platform == "win32":
            import msvcrt

            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return False
    return f


_dialog_root = None
_show_dialog = None  # tkinter.messagebox._show before dialogs_follow_focus() wrapped it


def dialogs_follow_focus(root) -> None:
    """Message boxes without a parent open over the window the operator is using, not over the main window:
    a confirm raised from a tool window used to come up behind it (bench 2026-11-12)."""
    global _dialog_root, _show_dialog
    _dialog_root = root
    if _show_dialog is not None:
        return
    _show_dialog = messagebox._show

    def show(*args, **options):
        if options.get("parent") is None:
            try:
                widget = _dialog_root.focus_get()
                options["parent"] = widget.winfo_toplevel() if widget is not None else _dialog_root
            except (KeyError, tk.TclError):  # a combobox drop-down has the focus, or the root is gone
                pass
        return _show_dialog(*args, **options)

    messagebox._show = show


def load_settings() -> dict:
    try:
        data = json.loads(_settings_path().read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):  # RecursionError: a very deeply nested file
        return {}
    return data if isinstance(data, dict) else {}  # a file of another shape must not stop the app


def save_settings(values: dict) -> None:
    path = _settings_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(values, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass  # a read-only home must not stop the app


def follow_dynamic_page(app, motor) -> None:
    """Every Monitor page of this motor (the tab, its detached window) shows the page its one RAM 09-17 holds."""
    views = [app.pages["monitor"]] + [w.page for w in app.axis_windows.values() if w.kind == "monitor"]
    for view in views:
        if view.motor is motor:
            view.follow_page(motor)


class CellPaint:
    """One coloured cell in a ttk Treeview. Tk 8.6 colours whole rows only (tags), so a bold Label sits over
    the cell of each row in `colours` (iid -> foreground). It shows the cell's own text after the next sync and
    keeps the row's stripe and selection colours. The Label handles no input: its mouse events are generated
    again on the tree (`_relay`), so selection, focus, scrolling and double clicks are the tree's own bindings."""

    def __init__(self, tree: ttk.Treeview, column: str):
        self.tree = tree
        self.column = column
        self.colours: dict[str, str] = {}
        self.labels: dict[str, tk.Label] = {}
        self._placed: dict[str, tuple] = {}
        self._defer_scroll = tree.tk.call("tk", "windowingsystem") == "win32"
        self._scroll_job = None
        self._due = False
        self._pressed: tuple[str, dict] | None = None  # the last press the tree got, relayed or its own
        heard = f"CellPaintHeard{tree}"  # its own tag: a <Double-1> bound on the tree hides no press from it
        tree.bind_class(heard, "<ButtonPress>", f"{tree.register(self._hear)} %b %x %y %X %Y %s %t")
        tree.bindtags((heard, *tree.bindtags()))
        for option in ("yscrollcommand", "xscrollcommand"):
            self._follow(option)
        for sequence in ("<Configure>", "<<TreeviewSelect>>", "<B1-Motion>", "<ButtonRelease-1>", "<Map>"):
            tree.bind(sequence, lambda _e: self.schedule(), add="+")

    def _follow(self, option: str) -> None:
        scrollbar = str(self.tree.cget(option))
        previous = None

        def follow(first, last):
            nonlocal previous
            self.tree.tk.call(scrollbar, first, last)
            if self._defer_scroll and previous is not None and first != previous:
                self._scrolling()
            previous = first
            self.schedule()

        self.tree[option] = follow

    def _scrolling(self):
        # Native Win32 Treeview text stays visible while moving. Moving a child HWND per
        # coloured cell exposes stale pixels until Windows finishes repainting the parent.
        root = self.tree.nametowidget(".")
        if self._scroll_job is not None:
            root.after_cancel(self._scroll_job)
        else:
            for iid in self._placed:
                self.labels[iid].place_forget()
            self._placed.clear()
        self._scroll_job = root.after(90, self._settled)

    def _settled(self):
        self._scroll_job = None
        self.sync()

    def paint(self, iid: str, colour: str) -> None:
        self.colours[iid] = colour
        self.schedule()

    def clear(self) -> None:
        self.colours.clear()
        self.schedule()

    def schedule(self) -> None:
        if not self._due:
            self._due = True
            _when_idle(self.tree, self.sync)

    def sync(self) -> None:
        self._due = False
        tree = self.tree
        if not tree.winfo_exists() or self._scroll_job is not None:
            return
        for iid in [k for k in self.labels if k not in self.colours or not tree.exists(k)]:
            self._placed.pop(iid, None)
            self.labels.pop(iid).destroy()
        selected = tree.selection()
        for iid, colour in self.colours.items():
            if not tree.exists(iid):
                continue
            box = tree.bbox(iid, self.column)
            if not box:
                if self._placed.pop(iid, None):
                    self.labels[iid].place_forget()
                continue
            chosen = iid in selected
            stripe = "odd" in tree.item(iid, "tags")
            style = (
                tree.set(iid, self.column),
                ON_ACCENT if chosen else colour,
                ACCENT if chosen else STRIPE if stripe else BG,
            )
            self._place(iid, box, style)

    def _place(self, iid, box, style):
        old_box, old_style = self._placed.get(iid, (None, None))
        label = self.labels.get(iid) or self._make(iid)
        if style != old_style:
            label.configure(text=style[0], fg=style[1], bg=style[2])
        if box != old_box:
            label.place(x=box[0], y=box[1], width=box[2], height=box[3])
        self._placed[iid] = box, style

    def _make(self, iid: str) -> tk.Label:
        label = tk.Label(self.tree, anchor="w", padx=4, pady=0, borderwidth=0, font=("TkHeadingFont",))
        label.bindtags((str(label),))  # the window's and "all" bindings get the event once, through the tree
        label.bind("<ButtonPress>", self._press)  # the wheel on X11 too: buttons 4 and 5
        label.bind("<ButtonRelease>", lambda e: self._relay(f"<ButtonRelease-{e.num}>", e))
        label.bind("<Motion>", lambda e: self._relay("<Motion>", e))
        label.bind("<MouseWheel>", lambda e: self._relay("<MouseWheel>", e, delta=e.delta))
        self.labels[iid] = label
        return label

    def _relay(self, sequence: str, event, **more) -> None:
        """The Label's event again on the tree: same place on the screen, same modifiers, same time."""
        tree = self.tree
        tree.event_generate(
            sequence,
            x=event.x_root - tree.winfo_rootx(),
            y=event.y_root - tree.winfo_rooty(),
            rootx=event.x_root,
            rooty=event.y_root,
            state=event.state,
            time=event.time,
            **more,
        )

    def _hear(self, button, x, y, rootx, rooty, state, time) -> None:
        self._pressed = (
            f"<ButtonPress-{button}>",
            {"x": x, "y": y, "rootx": rootx, "rooty": rooty, "state": state, "time": time},
        )

    def _press(self, event) -> None:
        """Tk counts a double click per window, and the Label's own press sits between the tree's last press
        and the one relayed now. So the tree first gets its last press once more, with no binding listening;
        whether the new press is a double click is then Tk's own comparison of the two."""
        tree = self.tree
        if self._pressed:
            tags = tree.bindtags()
            tree.bindtags(("CellPaintUnheard",))
            try:
                tree.event_generate(self._pressed[0], **self._pressed[1])
            finally:
                tree.bindtags(tags)
        self._relay(f"<ButtonPress-{event.num}>", event)
