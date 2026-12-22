import tkinter as tk
from dataclasses import dataclass
from tkinter import font, ttk

from . import theme
from .i18n import T


@dataclass
class _Row:
    values: list[str]
    tags: tuple[str, ...]
    background: int
    cells: list[int]
    state: bool | None = None


class CanvasTable(ttk.Frame):
    """One table on one canvas, header included. Tk copies a canvas to the screen in one go; tables or labels
    side by side paint one after another, and Windows showed their columns on different rows (2026-12-22)."""

    columns = ("name", "source", "value", "desc")

    def __init__(self, parent):
        super().__init__(parent)
        self.rows: dict[str, _Row] = {}
        self._selected = self._focus = ""
        self.titles = [T("項目"), T("來源 / 參數"), T("狀態 / 數值 / 功能"), T("說明")]
        style = ttk.Style(self)
        self.normal = font.nametofont("TkDefaultFont", root=self)
        self.bold = font.nametofont("TkHeadingFont", root=self)
        self.bg = style.lookup("Treeview", "background")
        self.fg = style.lookup("Treeview", "foreground")
        self.selected_bg = style.lookup("Treeview", "background", ("selected",))
        self.selected_fg = style.lookup("Treeview", "foreground", ("selected",))
        self.minimum = int(style.lookup("Treeview", "rowheight"))
        c = self.canvas = tk.Canvas(
            self, width=1, height=1, highlightthickness=0, bd=0, takefocus=True, bg=self.bg
        )
        self._ys = ttk.Scrollbar(self, command=self.yview)
        xs = ttk.Scrollbar(self, orient="horizontal", command=self.xview)
        c.configure(yscrollcommand=self._ys.set, xscrollcommand=xs.set)
        c.grid(row=0, column=0, sticky="nsew")
        self._ys.grid(row=0, column=1, sticky="ns")
        xs.grid(row=1, column=0, sticky="ew")
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        self.header = c.create_rectangle(
            0, 0, 1, 1, outline="", fill=style.lookup("Treeview.Heading", "background"), tags="heading"
        )
        self.labels = [
            c.create_text(
                0,
                0,
                text=t,
                font=self.bold,
                anchor="w",
                fill=style.lookup("Treeview.Heading", "foreground"),
                tags="heading",
            )
            for t in self.titles
        ]
        self.widths = [0] * len(self.columns)
        self._fonts = None
        self._resize()
        c.bind("<Configure>", self._resize)
        c.bind("<<ThemeChanged>>", self._resize)
        c.bind("<Button-1>", self._click)
        for key in ("Up", "Down", "Prior", "Next", "Home", "End"):
            c.bind(f"<{key}>", self._key)
        for modifier, view in (("", self.yview), ("Shift-", self.xview)):
            c.bind(f"<{modifier}MouseWheel>", lambda e, v=view: self._wheel(v, e.delta))
            if self.tk.call("tk", "windowingsystem") == "x11":
                for button, delta in ((4, 120), (5, -120)):
                    c.bind(f"<{modifier}Button-{button}>", lambda e, v=view, d=delta: self._wheel(v, d))

    @staticmethod
    def _wheel(view, delta):
        if delta:
            view("scroll", max(1, abs(delta) // 120) * (-1 if delta > 0 else 1), "units")
        return "break"

    def __getitem__(self, key):
        return self.columns if key == "columns" else super().__getitem__(key)

    def _grow(self, values):
        changed = False
        for i, value in enumerate(values):
            width = max(self.normal.measure(value), self.bold.measure(value)) + 24
            if width > self.widths[i]:
                self.widths[i] = width
                changed = True
        return changed

    def _resize(self, event=None):
        self.fit_fonts(force=True)

    def fit_fonts(self, *, force=False):
        signature = (self.normal.actual(), self.bold.actual())
        if signature == self._fonts and not force:
            return
        if signature != self._fonts:
            self._fonts = signature
            self.height = max(
                self.minimum, self.normal.metrics("linespace") + 4, self.bold.metrics("linespace") + 4
            )
            # as tall as the ttk headings of the other tabs: text, style padding and a 1 px border
            padding = self.tk.splitlist(ttk.Style(self).lookup("Treeview.Heading", "padding"))
            self.head = self.bold.metrics("linespace") + 2 * (int(str(padding[1])) + 1)
            self.canvas.configure(yscrollincrement=self.height)
            self._grow(self.titles)
            for row in self.rows.values():
                self._grow(row.values)
        self._layout()

    def _layout(self):
        self.width = max(sum(self.widths), self.canvas.winfo_width())
        self.starts = [sum(self.widths[:i]) for i in range(len(self.columns))]
        for n, row in enumerate(self.rows.values()):
            self._position(row.background, row.cells, self.head + n * self.height, self.height)
        self._region()

    def _position(self, bg, cells, y, height):
        self.canvas.coords(bg, 0, y, self.width, y + height)
        for x, cell in zip(self.starts, cells, strict=True):
            self.canvas.coords(cell, x + 6, y + height // 2)

    def _region(self):
        # Pad the final partial slot so the last row can scroll fully into view.
        extra = (self.canvas.winfo_height() - self.head) % self.height
        bottom = self.head + len(self.rows) * self.height + extra
        self.canvas.configure(scrollregion=(0, 0, self.width, bottom))
        self.yview("scroll", 0, "units")

    def yview(self, *args):
        result = self.canvas.yview(*args)
        if args:
            self._position(self.header, self.labels, self.canvas.canvasy(0), self.head)
        return result

    def xview(self, *args):
        return self.canvas.xview(*args)

    def get_children(self):
        return tuple(self.rows)

    def exists(self, iid):
        return iid in self.rows

    def insert(self, parent, index, *, iid, values, tags=()):
        c = self.canvas
        texts = list(map(str, values))
        row = self.rows[iid] = _Row(
            texts,
            tuple(tags),
            c.create_rectangle(0, 0, 1, 1, outline=""),
            [c.create_text(0, 0, text=t, anchor="w") for t in texts],
        )
        self._paint(iid)
        c.tag_raise("heading")
        if self._grow(texts):
            self._layout()
        else:
            top = self.head + (len(self.rows) - 1) * self.height
            self._position(row.background, row.cells, top, self.height)
            self._region()
        return iid

    def delete(self, *items):
        for iid in items:
            row = self.rows.pop(iid)
            self.canvas.delete(row.background, *row.cells)
        if not self.rows:
            self.widths = [0] * len(self.columns)
            self._grow(self.titles)
        if self._focus in items:
            self._focus = ""
        self._layout()
        if self._selected in items:
            self.selection_set("")

    def _appearance(self, iid):
        row = self.rows[iid]
        section = "section" in row.tags
        bg = theme.SECTION_BG if section else theme.STRIPE if "odd" in row.tags else self.bg
        fg = theme.SECTION_FG if section else theme.ACCENT if "link" in row.tags else self.fg
        if iid == self._selected:
            bg, fg = self.selected_bg, self.selected_fg
        yield {"fill": bg}
        for col in self.columns:
            state = col == "value" and row.state is not None
            colour = fg
            if state and iid != self._selected:
                colour = theme.OK if row.state else theme.DANGER
            yield {"fill": colour, "font": self.bold if section or state else self.normal}

    def _paint(self, iid, old=()):
        row = self.rows[iid]
        for i, (item, options) in enumerate(
            zip([row.background, *row.cells], self._appearance(iid), strict=True)
        ):
            if not old or old[i] != options:
                self.canvas.itemconfigure(item, options)

    def state_tag(self, iid, state):
        row = self.rows[iid]
        if row.state != state:
            old = list(self._appearance(iid))
            row.state = state
            self._paint(iid, old)

    def item(self, iid, option=None, *, values=None, tags=None):
        row = self.rows[iid]
        if option == "values":
            return tuple(row.values)
        if option == "tags":
            return row.tags
        if values is not None:
            texts = list(map(str, values))
            if texts != row.values:
                for cell, a, b in zip(row.cells, row.values, texts, strict=True):
                    if a != b:
                        self.canvas.itemconfigure(cell, text=b)
                row.values = texts
                if self._grow(texts):
                    self._layout()
        if tags is not None and tuple(tags) != row.tags:
            old = list(self._appearance(iid))
            row.tags = tuple(tags)
            self._paint(iid, old)
        return ()

    def set(self, iid, column, value=None):
        values = self.rows[iid].values.copy()
        i = self.columns.index(column)
        if value is None:
            return values[i]
        values[i] = str(value)
        return self.item(iid, values=values)

    def selection(self):
        return (self._selected,) if self._selected else ()

    def selection_set(self, iid):
        old = self._selected
        if old != iid:
            self._selected = iid
            for key in (old, iid):
                if key in self.rows:
                    self._paint(key)
            self.event_generate("<<TreeviewSelect>>")

    def focus(self, iid=None):
        if iid is not None:
            self._focus = iid
        return self._focus

    def identify_row(self, y):
        if y < self.head or y >= self.canvas.winfo_height():
            return ""
        index = int((self.canvas.canvasy(y) - self.head) // self.height)
        return self.get_children()[index] if 0 <= index < len(self.rows) else ""

    def bbox(self, iid=None, column=None, *args):
        if not isinstance(iid, str):
            return super().bbox(iid, column, *args)
        y = self.head + self.get_children().index(iid) * self.height - int(self.canvas.canvasy(0))
        if y < self.head or y >= self.canvas.winfo_height():
            return ""
        x, end = 0, self.width
        if column is not None:
            i = self.columns.index(column)
            x = self.starts[i]
            end = (*self.starts, self.width)[i + 1]
        return x - int(self.canvas.canvasx(0)), y, end - x, self.height

    def see(self, iid):
        index = self.get_children().index(iid)
        top = int(self.canvas.canvasy(0)) // self.height
        count = max(1, (self.canvas.winfo_height() - self.head) // self.height)
        target = min(index, max(top, index - count + 1))
        self.yview("scroll", target - top, "units")

    def _click(self, event):
        self.canvas.focus_set()
        if iid := self.identify_row(event.y):
            self.focus(iid)
            self.selection_set(iid)

    def _key(self, event):
        key = event.keysym
        if key in ("Prior", "Next"):
            self.yview("scroll", 1 if key == "Next" else -1, "pages")
        elif rows := self.get_children():
            i = rows.index(self._focus) if self._focus else -1
            index = {"Home": 0, "End": len(rows) - 1, "Up": i - 1, "Down": i + 1}[key]
            iid = rows[max(0, min(index, len(rows) - 1))]
            self.focus(iid)
            self.selection_set(iid)
            self.see(iid)
        return "break"
