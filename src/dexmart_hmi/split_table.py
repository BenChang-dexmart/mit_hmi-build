"""A table whose left columns stay put while the right ones scroll sideways."""

from tkinter import font as tkfont
from tkinter import ttk

from . import theme


class SplitTable(ttk.Frame):
    """Two Treeviews that scroll and select as one table, because a Treeview cannot freeze columns: the left
    ones stay put while the right ones scroll sideways."""

    STRETCH_LEFT_BELOW = 400  # px of right columns up to which the left side takes the spare room

    def __init__(self, parent, fixed: list[tuple[str, str, int]], text: str, height: int = 8):
        super().__init__(parent)
        self._text = text  # the left column that takes the spare room
        self._need = 0
        self.left = ttk.Treeview(self, columns=[c[0] for c in fixed], show="headings", height=height)
        self.right = ttk.Treeview(self, columns=[], show="headings", height=height)
        for key, title, width in fixed:
            self.left.heading(key, text=title, anchor="w")
            self.left.column(key, width=width, minwidth=30, anchor="w", stretch=False)
        self._title = self.left.heading(text, "text")
        self._few = True
        self._ys = ttk.Scrollbar(self, orient="vertical", command=self._yview)
        xs = self._xs = ttk.Scrollbar(self, orient="horizontal", command=self.right.xview)
        self.right.configure(xscrollcommand=xs.set)
        for tree, other in ((self.left, self.right), (self.right, self.left)):
            tree.configure(yscrollcommand=lambda a, b, other=other: self._scrolled(other, a, b))
            tree.bind("<<TreeviewSelect>>", lambda _e, tree=tree, other=other: self._selected(tree, other))
            tree.tag_configure("odd", background=theme.STRIPE)
            tree.tag_configure("off", foreground=theme.MUTED)
        self.left.grid(row=0, column=0, sticky="nsew")
        self.right.grid(row=0, column=1, sticky="nsew")
        self._ys.grid(row=0, column=2, sticky="ns")
        xs.grid(row=1, column=1, sticky="ew")
        self.rowconfigure(0, weight=1)
        self.left.bind("<Configure>", lambda _e: self._fit(), add="+")
        self.set_moving([])

    def _yview(self, *args):
        self.left.yview(*args)
        self.right.yview(*args)

    def _scrolled(self, other, first, last):
        self._ys.set(first, last)
        if abs(other.yview()[0] - float(first)) > 1e-9:
            other.yview_moveto(first)

    def _selected(self, tree, other):
        chosen = tree.selection()
        if other.selection() != chosen:
            other.selection_set(chosen)
            if chosen:
                other.focus(chosen[0])

    def _fit(self):
        """The text column is as wide as its longest text; with few right columns it also takes the spare room."""
        others = sum(self.left.column(c, "width") for c in self.left["columns"] if c != self._text)
        spare = self.left.winfo_width() - others if self._few else 0
        self.left.column(self._text, width=max(self._need, spare))

    @staticmethod
    def _ask(tree) -> None:
        """Make a Treeview ask for the width of its columns as they are now. It asks only when its column
        list is set (seen on Tk 8.6: two narrow columns left a blank strip, and a left side that had
        stretched kept that width and pushed twelve target columns out of the window)."""
        tree.configure(displaycolumns="#all")

    def set_moving(self, columns: list[tuple[str, str, int]]) -> None:
        """Replace the right-hand columns: (key, title, width)."""
        self.right.configure(columns=[c[0] for c in columns])
        for key, title, width in columns:
            self.right.heading(key, text=title, anchor="w")
            self.right.column(key, width=width, minwidth=40, anchor="w", stretch=False)
        self._ask(self.right)
        few = self._few = sum(c[2] for c in columns) <= self.STRETCH_LEFT_BELOW
        self.columnconfigure(0, weight=1 if few else 0)
        self.columnconfigure(1, weight=0 if few else 1)
        if few:
            self._xs.grid_remove()
        else:
            self._xs.grid()

    def clear(self) -> None:
        for tree in (self.left, self.right):
            tree.delete(*tree.get_children())
        self._need = tkfont.nametofont("TkDefaultFont").measure(self._title) + 24

    def insert(self, iid: str, fixed, moving) -> None:
        self.left.insert("", "end", iid=iid, values=fixed)
        self.right.insert("", "end", iid=iid, values=moving)
        name = fixed[list(self.left["columns"]).index(self._text)]
        self._need = max(self._need, min(theme.em(24), tkfont.nametofont("TkDefaultFont").measure(name) + 24))

    def update_row(self, iid: str, fixed, moving, tags) -> None:
        self.left.item(iid, values=fixed, tags=tags)
        self.right.item(iid, values=moving, tags=tags)

    def stripe(self) -> None:
        """Zebra rows, kept beside each row's own tags."""
        for n, iid in enumerate(self.left.get_children()):
            tags = [t for t in self.left.item(iid, "tags") if t != "odd"] + (["odd"] if n % 2 else [])
            self.left.item(iid, tags=tags)
            self.right.item(iid, tags=tags)
        self._fit()
        if not self._few:
            self._ask(self.left)

    def rows(self) -> tuple[str, ...]:
        return self.left.get_children()

    def select(self, iid: str) -> None:
        self.left.selection_set(iid)
        self.left.focus(iid)
