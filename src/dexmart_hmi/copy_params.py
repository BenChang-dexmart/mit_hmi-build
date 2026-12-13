"""Copy the EEP parameters of the current axis to other drives on the bus (golden-sample copy, HMI-CR-11).

比較 reads the source and every ticked target (EEP, read only) and fills the difference table. 開始複製 then
goes target by target: back up its EEP to JSON, write the ticked rows that differ with Motor.write_many (every
check runs before the first frame, stops at the first failure), read EEP again and report what still differs.
09-19 (node id) is never copied; a row a target would refuse is shown as such and not sent to it. A target with
another 1008h device name or firmware is selectable but marked and named again in the confirm. Parameter writes only:
nothing here makes a motor move. The rules without Tk are in copy_plan.py."""

import os
import tkinter as tk
from contextlib import suppress
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from tkinter import font as tkfont
from tkinter import ttk

from dexmart.snapshot import Snapshot

from . import copy_plan, theme
from . import log as hlog
from .copy_plan import Comparison, Report, TargetView
from .i18n import T
from .worker import JobCancelled, brief

ON, OFF = "☑", "☐"


class SourceChanged(Exception):
    """The source no longer holds what the comparison read: the table is out of date and nothing is written."""


class TargetChanged(Exception):
    pass


def target_changed(c: Comparison, motors) -> bool:
    return any(
        not v.error and (v.node not in motors or motors[v.node].driver is not v.driver) for v in c.targets
    )


def backup_dir():
    return hlog.log_dir().parent / "backups"


def save_eep_backup(snapshot: Snapshot, node: int, stamp: str) -> Path:
    """Keep every pre-write snapshot, including repeated writes to a node in the same second."""
    folder = backup_dir()
    folder.mkdir(parents=True, exist_ok=True)
    stem = f"eep-node{node}-{stamp}"
    text = snapshot.to_json()
    number = 1
    while True:
        suffix = "" if number == 1 else f"-{number}"
        path = folder / f"{stem}{suffix}.json"
        try:
            file = path.open("x", encoding="utf-8")
        except FileExistsError:
            number += 1
            continue
        try:
            with file:
                file.write(text)
                file.flush()
                os.fsync(file.fileno())
        except BaseException:
            with suppress(OSError):
                path.unlink()
            raise
        return path


def mismatch(source, target) -> str:
    """Empty when the target has the same 1008h device name and firmware as the source, else why not."""
    why = []
    if target.identity.device_name != source.identity.device_name:
        why.append(T("裝置名稱不同"))
    if target.identity.firmware_version != source.identity.firmware_version:
        why.append(T("韌體不同"))
    return "、".join(why)


def offset_ids(catalog) -> list[str]:
    """Rows whose parameter-file name says Offset or calibration (encoder, Hall and phase offsets, the position
    correction 01-23/24): per-motor values, left out by default. Two PJI106 of the same firmware differed in
    01-23/24 only among them (bench 2026-11-12: 65534/60549 against 0/21)."""
    words = ("offset", "校正", "correction", "calibrat")
    return sorted(pid for pid, e in (catalog or {}).items() if any(w in e.name.lower() for w in words))


def motor_offset_ids(motor) -> list[str]:
    """offset_ids of the file in use, plus those of the firmware's own file while 進階設定 chose another one:
    the names of that other file may not say which rows are this motor's calibration."""
    return sorted({*offset_ids(motor.catalog), *offset_ids(motor.firmware_catalog)})


def _view(wanted: dict[str, int], target, by_hand: set[str]) -> TargetView:
    """A target that gives no answer, has no parameter file or holds a write of unknown result gets `error`:
    nothing goes to it. A row the target's file marks reserved is refused unless the user chose it by hand
    as a reserved row of the source."""
    driver = target.driver
    try:
        now = target.read_all("eep").values
        differing = {pid: v for pid, v in wanted.items() if now.get(pid) != v}
        refused = {pid: brief(exc) for pid, exc in target.check_many(differing, "eep").items()}
    except Exception as exc:
        return TargetView(target.node, error=brief(exc))
    own = target.catalog or {}
    for pid in differing.keys() - by_hand - refused.keys():
        if pid in own and own[pid].unnamed:
            refused[pid] = f"{pid} is reserved in the parameter file of node {target.node}; not copied"
    return TargetView(target.node, now, refused, driver=driver)


def read_comparison(source, targets, excluded: set[str], stopped=lambda: False) -> Comparison:
    """Reads only: the source's EEP, then each target's EEP and which of the differing rows it would refuse
    (its own parameter file and the access level decide, Motor.check_many). A failed source read raises; a
    target that cannot be read gets its error in its TargetView."""
    values = source.read_all("eep").values
    catalog = source.catalog or {}
    wanted = copy_plan.copy_values(values, catalog, excluded)
    by_hand = {pid for pid in wanted if catalog[pid].unnamed}
    views = []
    for target in targets:
        if stopped():
            raise JobCancelled("compare stopped")
        views.append(_view(wanted, target, by_hand))
    return Comparison(wanted, copy_plan.left_out(values, catalog, excluded), tuple(views))


def copy_to(
    values: dict[str, int],
    target,
    stamp: str,
    stop=None,
    *,
    expected=None,
    refused: int = 0,
    driver=None,
) -> Report:
    """One target: backup, write, read back. Every failure goes into the report; nothing raises.
    expected: the rows that must equal the source afterwards (default: the rows written). The target's
    parameter file and the access level in force when each row goes out decide what it refuses (Motor).
    driver: the target's file at compare; Motor refuses every row once another file is in use."""
    report = Report(target.node, refused=refused)
    try:
        before = target.read_all("eep")
        path = save_eep_backup(before, target.node, stamp)
    except Exception as exc:  # no backup: nothing is written to this target
        report.error = T("備份失敗，未寫入：{e}", e=brief(exc))
        return report
    report.backup = str(path)
    try:
        results = target.write_many(values, "eep", confirm=True, stop=stop, driver=driver)
    except Exception as exc:  # refused before the first frame (range, mask, gate), or the link broke
        report.error, report.not_run = T("未寫入：{e}", e=brief(exc)), len(values)
        return report
    for r in results:
        if r.status == "failed":
            report.failed_at, report.error = r.id, r.error
        elif r.status == "written":
            report.written += 1
        elif r.status == "unchanged":
            report.unchanged += 1
        else:
            report.not_run += 1
    try:
        after = target.read_all("eep")
    except Exception as exc:
        report.error = (report.error + "; " if report.error else "") + T("讀回失敗：{e}", e=brief(exc))
        return report
    report.read_back = True
    wanted = values if expected is None else expected
    report.diff = [(k, v, after.values.get(k)) for k, v in sorted(wanted.items()) if after.values.get(k) != v]
    return report


def bind_ticks(tree, toggle, *, click: str = "tick") -> None:
    """Rows of a Treeview that carry a tick: Space on the row the arrow keys reached calls toggle(iid), and so
    does a click: on the first column (click="tick"), anywhere on the row ("row"), or nowhere ("none": this
    tree has no tick column). In a "row" list the tick alone shows the choice: a click leaves no highlighted
    row behind, so the highlight is only the keyboard's place."""

    def clicked(event):
        iid = tree.identify_row(event.y)
        if not iid:
            return
        if click == "row":
            toggle(iid)
            tree.after_idle(lambda: tree.winfo_exists() and tree.selection_set(()))
        elif tree.identify_column(event.x) == "#1":
            toggle(iid)

    def space(_event):
        iid = next(iter(tree.selection()), "") or tree.focus()
        if iid:
            toggle(iid)
        return "break"

    if click != "none":
        tree.bind("<Button-1>", clicked, add="+")
    tree.bind("<space>", space)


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


class GroupMenu:
    """One parameter group's exclusion list under its button. Not a tk.Menu: that closes at every tick
    (measured on Tk 8.6)."""

    ROWS = 16

    def __init__(self, dialog, parent, group: int, title: str, choices: list[copy_plan.Choice]):
        self.dialog = dialog
        self.group = group
        self.title = title
        self.choices = choices
        self.popup = None
        self.tree = None
        self.button = ttk.Menubutton(parent, takefocus=True)
        self.button.bind("<ButtonPress-1>", self._pressed)
        for key in ("<space>", "<Return>", "<KP_Enter>", "<Down>"):
            self.button.bind(key, self._key_open)
        self.refresh()

    def refresh(self) -> None:
        excluded = self.dialog.excluded
        count = sum(c.id in excluded for c in self.choices)
        self.button.configure(text=f"{self.group:02d} ({count})")
        if self.tree is not None:
            for c in self.choices:
                self.tree.set(c.id, "tick", ON if c.id in excluded else OFF)

    def _pressed(self, _event):
        if self.popup is not None:
            self.close()
        else:
            self.open()
        return "break"  # the dialog's own click binding would close the list again

    def _key_open(self, _event):
        self.open(keyboard=True)
        return "break"

    def open(self, keyboard: bool = False) -> None:
        dialog = self.dialog
        dialog.close_menus()
        if dialog.busy:
            return
        top = self.popup = tk.Toplevel(dialog)
        top.withdraw()
        top.overrideredirect(True)
        frame = tk.Frame(top, background=theme.BG, highlightthickness=1, highlightbackground=theme.BORDER)
        frame.pack(fill="both", expand=True)
        bar = ttk.Frame(frame, padding=(8, 6, 6, 4))
        bar.pack(fill="x")
        ttk.Label(bar, text=f"{self.group:02d} {self.title}", font=("TkHeadingFont",)).pack(side="left")
        ttk.Button(bar, text=T("清除"), command=lambda: self._all(False)).pack(side="right")
        ttk.Button(bar, text=T("全選"), command=lambda: self._all(True)).pack(side="right", padx=(12, 6))
        font = tkfont.nametofont("TkDefaultFont")
        name_width = max([font.measure(c.name) for c in self.choices] + [theme.em(8)]) + 24
        body = ttk.Frame(frame)
        body.pack(fill="both", expand=True)
        tree = self.tree = ttk.Treeview(
            body,
            columns=("tick", "id", "name"),
            show="",
            height=min(len(self.choices), self.ROWS),
            selectmode="browse",
        )
        tree.column("tick", width=34, anchor="center", stretch=False)
        tree.column("id", width=64, stretch=False)
        tree.column("name", width=name_width)
        tree.tag_configure("locked", foreground=theme.MUTED)
        for c in self.choices:
            tick = ON if c.id in dialog.excluded else OFF
            tree.insert("", "end", iid=c.id, values=(tick, c.id, c.name), tags=(c.kind,))
        tree.pack(side="left", fill="both", expand=True)
        if len(self.choices) > self.ROWS:
            bar_y = ttk.Scrollbar(body, orient="vertical", command=tree.yview)
            tree.configure(yscrollcommand=bar_y.set)
            bar_y.pack(side="right", fill="y")
        bind_ticks(tree, self._toggle, click="row")
        for key in ("<Return>", "<KP_Enter>"):
            tree.bind(key, lambda _e: self.close(focus=True))
        # no "break": the app-wide Esc emergency stop (bind_all) still runs
        top.bind("<Escape>", lambda _e: self.close(focus=True))
        top.bind("<FocusOut>", lambda _e: top.after_idle(self._focus_left))
        top.update_idletasks()
        x = self.button.winfo_rootx()
        y = self.button.winfo_rooty() + self.button.winfo_height()
        if y + top.winfo_reqheight() > top.winfo_screenheight():
            y = max(0, self.button.winfo_rooty() - top.winfo_reqheight())
        x = max(0, min(x, top.winfo_screenwidth() - top.winfo_reqwidth()))
        top.geometry(f"+{x}+{y}")
        top.deiconify()
        top.lift()
        first = self.choices[0].id
        tree.focus(first)
        if keyboard:
            tree.selection_set(first)
        tree.focus_force()

    def _focus_left(self):
        top = self.popup
        if top is None or not top.winfo_exists():
            return
        try:
            holder = top.focus_get()
        except (KeyError, tk.TclError):
            holder = None
        if holder is None or holder.winfo_toplevel() is not top:
            self.close()

    def close(self, focus: bool = False) -> None:
        top, self.popup, self.tree = self.popup, None, None
        if top is not None and top.winfo_exists():
            top.destroy()
        if focus and self.button.winfo_exists():
            self.button.focus_force()

    def _toggle(self, pid: str) -> None:
        choice = next(c for c in self.choices if c.id == pid)
        if choice.kind != "locked" and not self.dialog.busy:
            self.dialog.set_excluded(self.dialog.excluded ^ {pid})

    def _all(self, on: bool) -> None:
        if not self.dialog.busy:
            self.dialog.set_excluded(copy_plan.set_group(self.dialog.excluded, self.choices, on))
        if self.tree is not None:
            self.tree.focus_set()


class CopyDialog(tk.Toplevel):
    TARGET_WIDTH = 118

    def __init__(self, app):
        super().__init__(app)
        self.app = app
        self.source = src = app.motor
        self._driver = src.driver  # the menus and names come from this file: a change closes the window
        self.title(T("參數複製到多顆馬達") + f"   Node {src.node}")
        self.configure(background=theme.BG)
        self.busy = False
        self.comparison: Comparison | None = None
        self.unticked: set[str] = set()
        self.reports: list[Report] = []
        self._results_shown = False
        outer = ttk.Frame(self, padding=14)
        outer.pack(fill="both", expand=True)
        ttk.Label(
            outer,
            text=T(
                "來源：Node {n}  {d}  {f}（讀取 EEP）",
                n=src.node,
                d=src.identity.device_name,
                f=src.identity.firmware_version,
            ),
            font=("TkHeadingFont",),
        ).pack(anchor="w")
        self._build_targets(outer)
        self._build_exclusions(outer)
        buttons = ttk.Frame(outer)
        buttons.pack(side="bottom", fill="x", pady=(10, 0))
        self.go_btn = ttk.Button(buttons, text=T("開始複製"), style="Accent.TButton", command=self.start)
        self.go_btn.pack(side="right")
        ttk.Button(buttons, text=T("關閉"), command=self.destroy).pack(side="right", padx=(0, 8))
        detail = tk.Frame(outer, background=theme.PANEL)
        detail.pack(side="bottom", fill="x", pady=(8, 0))
        self.detail = tk.Text(
            detail,
            height=3,
            wrap="word",
            relief="flat",
            font="TkDefaultFont",
            background=theme.PANEL,
            foreground=theme.TEXT,
            padx=8,
            pady=6,
            takefocus=False,
            state="disabled",
        )
        detail_scroll = ttk.Scrollbar(detail, orient="vertical", command=self.detail.yview)
        self.detail.configure(yscrollcommand=detail_scroll.set)
        detail_scroll.pack(side="right", fill="y")
        self.detail.pack(side="left", fill="x", expand=True)
        bar = ttk.Frame(outer)
        bar.pack(fill="x", pady=(8, 0))
        self.compare_btn = ttk.Button(bar, text=T("比較"), command=self.compare)
        self.compare_btn.pack(side="left")
        self.status = ttk.Label(bar, text="")
        self.status.pack(side="left", padx=(12, 0))
        self.stage = ttk.LabelFrame(outer, text=T("差異"), padding=6)
        self.stage.pack(fill="both", expand=True, pady=(8, 0))
        self.table = SplitTable(
            self.stage,
            [("tick", ON, 36), ("id", "ID", 64), ("name", T("參數"), 200), ("source", T("來源"), 76)],
            text="name",
        )
        self.table.left.heading("tick", command=self._toggle_all_rows)
        for tree in (self.table.left, self.table.right):
            bind_ticks(tree, self._toggle_row, click="tick" if tree is self.table.left else "none")
            tree.bind("<<TreeviewSelect>>", self._row_selected, add="+")
        self.result = theme.table(
            self.stage,
            [
                ("node", "Node", 80, False),
                ("written", T("寫入"), 70, False),
                ("outcome", T("結果"), 320, True),
                ("backup", T("備份"), 320, True),
            ],
            height=8,
        )
        self.result.tag_configure("bad", foreground=theme.DANGER)
        self.result.bind("<<TreeviewSelect>>", self._result_selected)
        self.table.pack(fill="both", expand=True)
        self.bind("<ButtonPress-1>", lambda _e: self.close_menus(), add="+")
        self.bind("<Configure>", lambda e: e.widget is self and self.close_menus(), add="+")
        self._sync_buttons()
        width = min(1040, self.winfo_screenwidth() - 80)
        height = min(800, self.winfo_screenheight() - 120)
        self.geometry(f"{width}x{height}")
        self.minsize(min(820, width), min(700, height))

    # ------------------------------------------------------------------ targets
    def _build_targets(self, outer):
        app, src = self.app, self.source
        box = ttk.LabelFrame(outer, text=T("目標馬達"), padding=8)
        box.pack(fill="x", pady=(10, 0))
        self.chosen: set[int] = set()
        self.mismatch: dict[int, str] = {}  # every selectable target: "" or why it differs from the source
        self.targets: ttk.Treeview | None = None
        others = [n for n in sorted(app.controller.motors) if n != src.node and n in app.online]
        if not others:
            ttk.Label(box, text=T("匯流排上沒有其他在線的馬達。"), style="Muted.TLabel").pack(anchor="w")
            return
        columns = [
            ("tick", OFF, 36),
            ("node", "Node", 76),
            ("name", T("裝置名稱"), 160),
            ("fw", T("韌體"), 250),
            ("note", "", 180),
        ]
        tree = self.targets = ttk.Treeview(
            box,
            columns=[c[0] for c in columns],
            show="headings",
            height=min(max(len(others), 2), 4),
            selectmode="browse",
        )
        for key, title, width in columns:
            tree.heading(key, text=title, anchor="w")
            tree.column(key, width=width, minwidth=30, anchor="w", stretch=key == "note")
        tree.heading("tick", command=self._toggle_all_targets)
        tree.tag_configure("mismatch", foreground=theme.DANGER)
        for n in others:
            m = app.controller.motors[n]
            why = self.mismatch[n] = mismatch(src, m)
            values = (OFF, f"Node {n}", m.identity.device_name, m.identity.firmware_version)
            note, tags = (f"⚠ {why}", ("mismatch",)) if why else ("", ())
            tree.insert("", "end", iid=str(n), values=(*values, note), tags=tags)
        scroll = ttk.Scrollbar(box, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        if len(others) > 4:
            scroll.pack(side="right", fill="y")
        tree.pack(side="left", fill="x", expand=True)
        bind_ticks(tree, lambda iid: self.set_targets(self.chosen ^ {int(iid)}), click="row")

    def _toggle_all_targets(self):
        everyone = set(self.mismatch)
        self.set_targets(set() if self.chosen == everyone else everyone)

    def set_targets(self, nodes: set[int]) -> None:
        tree = self.targets
        if self.busy or tree is None:
            return
        self.chosen = set(nodes)
        for iid in tree.get_children():
            tree.set(iid, "tick", ON if int(iid) in self.chosen else OFF)
        tree.heading("tick", text=ON if self.chosen == set(self.mismatch) else OFF)
        self._invalidate()

    # ------------------------------------------------------------------ exclusions
    def _build_exclusions(self, outer):
        src = self.source
        box = ttk.LabelFrame(outer, text=T("不複製"), padding=8)
        box.pack(fill="x", pady=(10, 0))
        catalog = src.catalog or {}
        self._locked = self.app.locked_ids(catalog)
        choices = copy_plan.menus(catalog, locked=self._locked, offsets=motor_offset_ids(src))
        self.excluded = copy_plan.default_excluded(choices)
        self.menus: dict[int, GroupMenu] = {}
        if not choices:
            ttk.Label(box, text=T("來源沒有參數檔，無法複製。"), style="Muted.TLabel").pack(anchor="w")
            return
        titles = src.driver.groups if src.driver else {}
        for column, (group, rows) in enumerate(choices.items()):
            menu = self.menus[group] = GroupMenu(self, box, group, titles.get(group) or f"P{group}", rows)
            menu.button.grid(row=0, column=column, sticky="ew", padx=3)
            box.columnconfigure(column, weight=1, uniform="menu")

    def set_excluded(self, excluded: set[str]) -> None:
        self.excluded = set(excluded)
        for menu in self.menus.values():
            menu.refresh()
        self._invalidate()

    def close_menus(self) -> None:
        for menu in self.menus.values():
            menu.close()

    # ------------------------------------------------------------------ state
    def _invalidate(self):
        """Source, targets or exclusions changed: the comparison no longer says what a write would do."""
        self.comparison = None
        self.unticked = set()
        self.table.clear()
        self.table.set_moving([])
        self.status.configure(text="")
        if not self._results_shown:
            self._show_detail("")
        self._sync_buttons()

    def _sync_buttons(self):
        ready = self.comparison is not None and bool(copy_plan.plan(self.comparison, self.unticked))
        self.go_btn.state(["!disabled"] if ready and not self.busy else ["disabled"])
        can_compare = bool(self.menus) and self.targets is not None and not self.busy
        self.compare_btn.state(["!disabled"] if can_compare else ["disabled"])

    def _set_busy(self, busy: bool, text: str = ""):
        self.busy = busy
        if busy:
            self.close_menus()
            self.status.configure(text=text)
        self._sync_buttons()

    def _show_detail(self, text: str):
        self.detail.configure(state="normal")
        self.detail.delete("1.0", "end")
        self.detail.insert("end", text)
        self.detail.configure(state="disabled")

    def _show_stage(self, results: bool):
        if self._results_shown and not results:
            self._show_detail("")
        self._results_shown = results
        self.stage.configure(text=T("複製結果") if results else T("差異"))
        frame = self.nametowidget(self.result.winfo_parent())  # theme.table puts the tree in a frame
        hide, show = (self.table, frame) if results else (frame, self.table)
        hide.pack_forget()
        show.pack(fill="both", expand=True)

    def _bound(self) -> bool:
        """False, with a notice, once the connection or the source's parameter file is no longer the one
        this window was opened with."""
        controller = self.app.controller
        same = controller is not None and controller.motors.get(self.source.node) is self.source
        if same and self.source.driver is self._driver:
            return True
        self.app.warn(T("參數複製"), T("連線已變更，請重新開啟此視窗。"), parent=self)
        self.destroy()
        return False

    def _controlled(self, nodes) -> bool:
        """01-11 goes with the copy, and a write stalls MIT: never into an axis a control window holds."""
        motors = self.app.controller.motors
        return any(self.app.refuse_while_controlled(T("參數複製"), motors[n]) for n in nodes)

    def _level_changed(self) -> bool:
        """The access level was changed while the window was open: the menus start over."""
        locked = self.app.locked_ids(self.source.catalog or {})
        if locked == self._locked:
            return False
        self._locked = locked
        choices = copy_plan.menus(
            self.source.catalog or {}, locked=locked, offsets=motor_offset_ids(self.source)
        )
        for group, menu in self.menus.items():
            menu.choices = choices[group]
        self.set_excluded(copy_plan.default_excluded(choices))
        self.status.configure(text=T("存取等級已變更，請重新比較。"))
        return True

    def _void_if_target_changed(self, c: Comparison) -> bool:
        if not target_changed(c, self.app.controller.motors):
            return False
        self._void_for_target()
        return True

    def _void_for_target(self):
        self._invalidate()
        self.status.configure(text=T("目標的驅動器型號在比較之後改變了，未寫入，請重新比較。"))

    # ------------------------------------------------------------------ compare
    def compare(self):
        if self.busy or not self._bound():
            return
        chosen = sorted(self.chosen)
        if not chosen:
            self.app.warn(T("參數複製"), T("請勾選目標馬達。"), parent=self)
            return
        if self._controlled(chosen):
            return
        self._level_changed()
        self._invalidate()
        excluded = set(self.excluded)
        app, source = self.app, self.source
        targets = [app.controller.motors[n] for n in chosen]
        gen = app.stop_gen
        self._show_stage(results=False)
        self._set_busy(True, T("進行中，請耐心等待…"))

        def job():
            return read_comparison(source, targets, excluded, stopped=lambda: app.stop_gen != gen)

        def done(result):
            if isinstance(result, BaseException):
                hlog.info("copy params compare", error=f"{type(result).__name__}: {result}")
            if not self.winfo_exists():
                return
            self._set_busy(False)
            if isinstance(result, JobCancelled):
                self.status.configure(text=T("已按停止，未執行"))
                return
            if isinstance(result, BaseException):
                self.status.configure(text=T("讀取來源失敗，未寫入：{e}", e=brief(result)))
                return
            if not self._bound():  # the source's file changed while it read: its catalog may be gone
                return
            if self._level_changed():  # while it read: the table would name rows the level now hides
                return
            self.comparison = result
            self._fill_table(result)

        app.worker.submit(job, done, done)

    def _cells(self, c: Comparison, pid: str):
        ticked = pid not in self.unticked
        cells = []
        for target in c.targets:
            kind = c.cell(pid, target)
            now = target.values.get(pid, "")
            if kind == "none":
                cells.append("—")
            elif kind == "same":
                cells.append("=")
            elif kind == "refused":
                cells.append(f"✕ {now}")
            else:
                cells.append(f"{now} → {c.wanted[pid]}" if ticked else f"{now}")
        return cells

    def _row(self, c: Comparison, pid: str):
        catalog = self.source.catalog or {}
        name = catalog[pid].name if pid in catalog else ""
        ticked = pid not in self.unticked
        return (ON if ticked else OFF, pid, name, c.wanted[pid]), self._cells(c, pid)

    def _fill_table(self, c: Comparison):
        self.table.clear()
        self.table.set_moving(
            [
                (str(t.node), f"Node {t.node}" + (" ⚠" if t.error else ""), self.TARGET_WIDTH)
                for t in c.targets
            ]
        )
        for pid in c.rows():
            self.table.insert(pid, *self._row(c, pid))
        self.table.stripe()
        self._refresh_counts(c)
        rows = self.table.rows()
        if rows:
            self.table.select(rows[0])
        else:
            self._row_selected()

    def _refresh_counts(self, c: Comparison):
        n = copy_plan.counts(c, self.unticked)
        parts = [T("將寫入 {w} 列", w=n.write)]
        if n.unticked:
            parts.append(T("已取消 {u} 列", u=n.unticked))
        if n.refused:
            parts.append(T("目標拒絕 {r} 格", r=n.refused))
        if n.left_out:
            parts.append(T("不複製但不同 {x} 列", x=n.left_out))
        self.status.configure(text="　".join(parts))
        every = not self.unticked
        self.table.left.heading("tick", text=ON if every else OFF)
        self._sync_buttons()

    def _set_unticked(self, c: Comparison, unticked: set[str], rows):
        self.unticked = unticked
        for pid in rows:
            tags = [t for t in self.table.left.item(pid, "tags") if t != "off"]
            self.table.update_row(pid, *self._row(c, pid), tags + ["off"] * (pid in unticked))
        self._refresh_counts(c)
        self._row_selected()

    def _toggle_row(self, pid: str):
        c = self.comparison
        if not self.busy and c is not None:
            self._set_unticked(c, self.unticked ^ {pid}, [pid])

    def _toggle_all_rows(self):
        c = self.comparison
        if not self.busy and c is not None:
            rows = self.table.rows()
            self._set_unticked(c, set() if self.unticked else set(rows), rows)

    def _row_selected(self, _event=None):
        c = self.comparison
        if c is None:
            return
        failed = [T("Node {n}：未比較（{e}）", n=t.node, e=t.error) for t in c.targets if t.error]
        chosen = self.table.left.selection()
        if not chosen:
            self._show_detail("\n".join(failed))
            return
        pid = chosen[0]
        _tick, _pid, name, value = self._row(c, pid)[0]
        lines = [f"{pid}　{name}　" + T("來源 {v}", v=value)]
        for target in c.targets:
            kind = c.cell(pid, target)
            now = target.values.get(pid)
            if kind == "change" and pid not in self.unticked:
                lines.append(f"Node {target.node}：{now} → {value}")
            elif kind == "change":
                lines.append(T("Node {n}：目前 {v}，已取消，不寫入", n=target.node, v=now))
            elif kind == "refused":
                lines.append(
                    T(
                        "Node {n}：目前 {v}，目標拒絕，不寫入（{e}）",
                        n=target.node,
                        v=now,
                        e=target.refused[pid],
                    )
                )
        self._show_detail("\n".join(lines + failed))

    # ------------------------------------------------------------------ write
    def start(self):
        c = self.comparison
        if self.busy or c is None or not self._bound():
            return
        title = T("參數複製")
        app, source = self.app, self.source
        if app.mit_active():  # the confirm is modal: it would hide the stop button
            hlog.info("refused while MIT", what="copy params")
            app.warn(title, T("MIT 控制執行中，請先停止再複製參數。"))
            return
        nodes = [t.node for t in c.targets]
        if self._controlled(nodes) or self._level_changed() or self._void_if_target_changed(c):
            return
        unticked = set(self.unticked)
        plans = copy_plan.plan(c, unticked)
        if not plans:
            return
        text = T("把 Node {s} 的 EEP 參數寫入 Node {t}？", s=source.node, t=", ".join(map(str, plans)))
        text += "\n\n" + "\n".join(T("Node {n}：{k} 列", n=n, k=len(values)) for n, values in plans.items())
        if self._locked:
            text += "\n\n" + T("工程級參數 {k} 個不會寫入（需要存取等級 3）。", k=len(self._locked))
        odd = [f"Node {n}：{self.mismatch[n]}" for n in plans if self.mismatch[n]]
        if odd:
            text += "\n\n" + T("注意，下列目標與來源不同：") + "\n" + "\n".join(odd)
        gen = app.stop_gen
        if not app.ask(title, text, parent=self, icon="warning"):
            return
        # the box ran the event loop: a stop, an Enable, a reconnect or a new comparison may have come in
        if not self.winfo_exists() or self.comparison is not c or not self._bound():
            return
        if self._level_changed() or self._void_if_target_changed(c):
            return
        if app.stop_gen != gen or app.mit_active() or self._controlled(nodes):
            self.status.configure(text=T("未寫入"))
            return
        hlog.info(
            "copy params",
            source=source.node,
            targets={n: len(values) for n, values in plans.items()},
            excluded=len(c.left_out),
            unticked=sorted(unticked),
            odd=odd,
        )
        motors = app.controller.motors
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        self._set_busy(True, T("進行中，請耐心等待…"))

        def stopped():
            return app.stop_gen != gen

        driver = source.driver

        def job():
            # a file change queued ahead of this job: the rows were chosen from the old file
            if source.driver is not driver:
                raise SourceChanged
            now = source.read_all("eep").values
            if any(now.get(pid) != value for pid, value in c.wanted.items()):
                raise SourceChanged
            if target_changed(c, motors):
                raise TargetChanged
            reports = []
            for view in c.targets:
                node = view.node
                refused = sum(pid not in unticked for pid in view.refused)
                if view.error:
                    reports.append(Report(node, error=T("未比較，未寫入：{e}", e=view.error)))
                elif node not in plans:
                    reports.append(Report(node, idle=True, refused=refused))
                elif stopped():
                    reports.append(Report(node, stopped=True))
                else:  # an e-stop during a target leaves its remaining rows not_run
                    reports.append(
                        copy_to(
                            plans[node],
                            motors[node],
                            stamp,
                            stop=stopped,
                            expected=copy_plan.expected(c, unticked, view),
                            refused=refused,
                            driver=view.driver,
                        )
                    )
            return reports

        def done(reports):
            if isinstance(reports, BaseException):
                hlog.info("copy params", error=f"{type(reports).__name__}: {reports}")
            else:
                for r in reports:  # logged even when the dialog was closed meanwhile
                    hlog.info(
                        "copy params result",
                        **{k: v for k, v in asdict(r).items() if k != "diff"},
                        diff=len(r.diff),
                    )
            if not self.winfo_exists():
                return
            self._set_busy(False)
            if isinstance(reports, SourceChanged):
                self._invalidate()
                self.status.configure(text=T("來源的參數在比較之後改變了，未寫入，請重新比較。"))
                return
            if isinstance(reports, TargetChanged):
                self._void_for_target()
                return
            if isinstance(reports, BaseException):  # the source was not read: no target was touched
                self.status.configure(text=T("未寫入：{e}", e=brief(reports)))
                return
            self._show_results(reports)

        app.submit_write(job, done, done)

    def _show_results(self, reports: list[Report]):
        self._invalidate()  # the targets changed: a new comparison says what still differs
        self.reports = reports
        self.result.delete(*self.result.get_children())
        for r in reports:
            self.result.insert(
                "",
                "end",
                iid=str(r.node),
                values=(f"Node {r.node}", r.written, copy_plan.outcome(r), r.backup),
                tags=() if copy_plan.succeeded(r) else ("bad",),
            )
        self._show_stage(results=True)
        good = sum(copy_plan.succeeded(r) for r in reports)
        self.status.configure(
            text=T("{a}／{n} 顆完成，驅動器重新上電後才生效", a=good, n=len(reports))
            if any(r.written for r in reports)
            else T("{a}／{n} 顆完成", a=good, n=len(reports))
        )
        first = next((r for r in reports if not copy_plan.succeeded(r)), reports[0])
        self.result.selection_set(str(first.node))
        self.result.focus(str(first.node))

    def _result_selected(self, _event=None):
        chosen = self.result.selection()
        report = next((r for r in self.reports if chosen and str(r.node) == chosen[0]), None)
        if report is not None:
            self._show_detail(copy_plan.details(report))
