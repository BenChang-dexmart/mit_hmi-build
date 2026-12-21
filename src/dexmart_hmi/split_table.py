"""Tables made of Treeviews side by side that scroll and select as one."""

from tkinter import font as tkfont
from tkinter import ttk

from . import theme


class LinkedTable(ttk.Frame):
    """The panes must hold the same row ids and heights."""

    def _link(self, *trees, focus_selection=False):
        self._focus_selection = focus_selection
        self.trees = trees
        self._ys = ttk.Scrollbar(self, orient="vertical", command=trees[0].yview)
        self._following = False
        for tree in trees:
            tree.configure(yscrollcommand=lambda a, b, tree=tree: self._scrolled(tree, a, b))
            tree.bind("<<TreeviewSelect>>", lambda _e, tree=tree: self._selected(tree))
            # Class bindings call the Tcl widget directly. Mirror the operation before
            # it returns, even for see() inside keyboard navigation.
            callback = tree.register(lambda *args, tree=tree: self._mirror(tree, args))
            body = """
                if {$code == 0 && [llength $cmd] > 2 && [lindex $cmd 1] in {see yview focus}} {
                    $callback {*}[lrange $cmd 1 end]
                }
            """
            trace = ("apply", ("callback cmd code result op", body), callback)
            tree.tk.call("trace", "add", "execution", tree, "leave", trace)

    def _mirror(self, source, args):
        if self._following or (self._focus_selection and args[0] == "focus"):
            return
        self._following = True
        try:
            for tree in self.trees:
                if tree is not source:
                    tree.tk.call(tree, *args)
        finally:
            self._following = False

    def _scrolled(self, source, first, last):
        self._ys.set(first, last)
        for tree in self.trees:
            if tree is not source and abs(tree.yview()[0] - float(first)) > 1e-9:
                self._mirror(source, ("yview", "moveto", first))
                break

    def _selected(self, source):
        chosen = source.selection()
        for tree in self.trees:
            if tree.selection() != chosen:
                tree.selection_set(chosen)
                if chosen and self._focus_selection:
                    tree.focus(chosen[0])


class SplitTable(LinkedTable):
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
        self._link(self.left, self.right, focus_selection=True)
        xs = self._xs = ttk.Scrollbar(self, orient="horizontal", command=self.right.xview)
        self.right.configure(xscrollcommand=xs.set)
        for tree in self.trees:
            tree.tag_configure("odd", background=theme.STRIPE)
            tree.tag_configure("off", foreground=theme.MUTED)
        self.left.grid(row=0, column=0, sticky="nsew")
        self.right.grid(row=0, column=1, sticky="nsew")
        self._ys.grid(row=0, column=2, sticky="ns")
        xs.grid(row=1, column=1, sticky="ew")
        self.rowconfigure(0, weight=1)
        self.left.bind("<Configure>", lambda _e: self._fit(), add="+")
        self.set_moving([])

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
