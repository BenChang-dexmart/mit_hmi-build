"""The OD tab (檢視 → OD): the CANopen object dictionary of the drive, from its EDS file (dexmart.eds). One row
per object, the sub-indexes under it. Values are read when an object is opened, and the rows in view again every
REFRESH_MS while the tab is shown; never all at once.

A double-click on an EEP or RAM parameter (eds.writable_parameter) opens the 參數 page's keypad, which owns
every parameter rule. At access level 3 a double-click on any other object the EDS calls writable (user
2026-11-30) opens ObjectDialog, which writes through Motor.write_object; nothing else here downloads."""

import re
import tkinter as tk
from dataclasses import dataclass
from tkinter import font as tkfont
from tkinter import ttk

from dexmart import eds
from dexmart.catalog import build_catalog
from dexmart.driverlist import _load
from dexmart.errors import ReadbackMismatchError, SdoAbortError, SdoProtocolError
from dexmart.motor import (
    ENGINEER_LEVEL,
    ObjectPath,
    ObjectRefusal,
    object_is_cia402_stop,
    object_is_stop,
    object_route,
)
from dexmart.params import ParamId, load_params, parameter_at

from . import log, theme
from .i18n import T
from .pages import Page
from .worker import brief

REFRESH_MS = 500

_ACCESS = {
    "ro": "唯讀",
    "wo": "唯寫",
    "rw": "讀寫",
    "rww": "讀寫（可對應 RPDO）",
    "rwr": "讀寫（可對應 TPDO）",
    "const": "常數",
}


def access_text(access: str) -> str:
    return T(_ACCESS[access]) if access in _ACCESS else access


@dataclass(frozen=True)
class Row:
    iid: str  # "3001" for an object, "3001:0B" for a sub-index
    parent: str  # "" for an object
    label: str  # "3001h", "3001h:0B"
    name: str
    type: str  # ARRAY or RECORD for an object with sub-indexes, else the data type
    access: str
    detail: str  # the parameter's description, or the remarks the EDS has under the entry
    entry: eds.OdEntry | None  # None for an object with sub-indexes: it has no value of its own
    param: tuple[str, str] | None  # (id, "eep" | "ram") when a double-click opens the keypad
    write_range: tuple[int, int] | None = None  # (lowest, highest) when ObjectDialog writes it at level 3


@dataclass(frozen=True)
class Written:
    back: int | None  # what the drive read back, None for a write-only object


@dataclass(frozen=True)
class ReadbackDiffers:
    """The download landed but the read-back differs: not a failed write."""

    error: ReadbackMismatchError


def _write_range(entry: eds.OdEntry) -> tuple[int, int] | None:
    """An object the EDS calls writable, of an integer type, that Motor.write_object has a path for."""
    if not entry.writable or isinstance(object_route(entry.index), ObjectRefusal):
        return None
    return entry.value_range()


def _moves(entry: eds.OdEntry) -> bool:
    route = object_route(entry.index)
    return isinstance(route, ObjectPath) and route.moves


def build_rows(dictionary: eds.Dictionary, driver, catalog, locked) -> list[Row]:
    """The tree's rows in order. A row of the five parameter tables takes its name and description from the
    parameter file (`catalog`, in the interface language) with its id in front; a reserved one, one in
    `locked` (engineer level at access level 0) and every other object keep the EDS name."""
    rows = []
    for index, obj in dictionary.objects.items():
        top = f"{index:04X}"
        if not obj.is_var:
            rows.append(Row(top, "", f"{top}h", obj.name, obj.kind, "", "　".join(obj.notes), None, None))
        for e in obj.entries:
            found = parameter_at(e.index, e.sub)
            pid = found[0] if found else None
            file_row = driver.params.get(pid) if driver is not None and pid is not None else None
            name, detail = e.name, "　".join(e.notes)
            if pid is not None and file_row is not None and not file_row.reserved and pid in (catalog or {}):
                if pid not in locked:
                    name, detail = f"{pid}  {catalog[pid].name}", catalog[pid].description
            iid, parent = (top, "") if obj.is_var else (f"{top}:{e.sub:02X}", top)
            label = f"{top}h" if obj.is_var else f"{top}h:{e.sub:02X}"
            param = eds.writable_parameter(e, driver)
            write_range = _write_range(e) if param is None else None
            rows.append(Row(iid, parent, label, name, e.type_name, e.access, detail, e, param, write_range))
    return rows


_INDEX = re.compile(r"(?:0x)?([0-9a-f]{1,4})h?(?:\s*(?::|sub)\s*([0-9a-f]{1,2})h?)?")


def visible_rows(rows: list[Row], text: str) -> set[str] | None:
    """The iids a search text shows, None for no filter. The text is the start of an index ("6040", "0x6040",
    "60" for every 60xxh), an index with a sub-index ("3001:0B") or a part of a name, ignoring case. A found
    sub-index shows with its object, a found object with all its sub-indexes."""
    needle = text.strip().casefold()
    if not needle:
        return None
    m = _INDEX.fullmatch(needle)
    prefix, sub = (m[1].upper(), None if m[2] is None else int(m[2], 16)) if m else ("", None)
    shown: set[str] = set()
    whole: set[str] = set()
    for r in rows:
        top = r.parent or r.iid
        named = needle in r.name.casefold()
        indexed = m is not None and top.startswith(prefix)
        if r.parent:
            if named or (indexed and r.entry is not None and r.entry.sub == sub):
                shown.update((top, r.iid))
        elif named or (indexed and (sub is None or (sub == 0 and r.entry is not None))):
            whole.add(top)
    return shown | whole | {r.iid for r in rows if r.parent in whole}


def value_text(entry: eds.OdEntry, data: bytes | BaseException) -> str:
    """The value cell: decimal and hex for an integer, the text of a string, the bytes for anything else.
    A read the drive refused shows the abort code and its text."""
    if isinstance(data, SdoAbortError):
        return f"{data.code:08X}h {data.text}"
    if isinstance(data, BaseException):
        return str(data)
    value = entry.decode(data)
    if isinstance(value, int):
        return f"{value} (0x{value & (1 << entry.size * 8) - 1:0{entry.size * 2}X})"
    return value if isinstance(value, str) else value.hex(" ").upper()


def file_label(file: eds.EdsFile) -> str:
    return f"{file.model} V{file.version:04d}{file.revision}"


class OdPage(Page):
    def __init__(self, master, app):
        super().__init__(master, app)
        bar = ttk.Frame(self, padding=(0, 0, 0, 4))
        bar.pack(side="top", fill="x")
        ttk.Label(bar, text=T("搜尋")).pack(side="left")
        self.search = tk.StringVar()
        self.search_entry = ttk.Entry(bar, textvariable=self.search, width=22)
        self.search_entry.pack(side="left", padx=(6, 0))
        self.search.trace_add("write", lambda *_: self._filter())
        # no "break": the app-wide Esc emergency stop (bind_all) still runs
        self.search_entry.bind("<Escape>", lambda _e: self.after_idle(lambda: self.search.set("")), add="+")
        self.reread = ttk.Button(bar, text=T("重新讀取"), command=self.read_open)
        self.reread.pack(side="left", padx=(10, 0))
        ttk.Label(bar, text="EDS").pack(side="left", padx=(16, 0))
        self.eds_box = ttk.Combobox(bar, state="readonly", width=17)
        self.eds_box.pack(side="left", padx=(6, 0))
        self.eds_box.bind("<<ComboboxSelected>>", lambda _e: self._offline_picked())
        self.file_text = ttk.Label(bar, text="", style="Muted.TLabel")
        bar.bind("<Configure>", self._fit_bar)
        self.desc = ttk.Label(self, text="", style="Desc.TLabel", anchor="nw", justify="left", wraplength=900)
        self.desc.bind("<Configure>", lambda e: self.desc.configure(wraplength=max(200, e.width - 16)))
        self.desc.pack(side="bottom", fill="x", pady=(4, 0))
        frame, self.tree = theme.tree_table(
            self,
            T("索引"),
            [
                ("name", T("名稱"), 300, False),
                ("type", T("資料型別"), 130, False),
                ("access", T("存取"), 60, False),
                ("value", T("數值"), 240, False),
            ],
        )
        font = tkfont.nametofont("TkDefaultFont")
        self.tree.column("#0", width=font.measure("3001h:0B") + 56, minwidth=60, stretch=False)
        self.tree.column("type", width=font.measure("VISIBLE_STRING") + 20)
        self.tree.column("access", width=max(font.measure(access_text(a)) for a in _ACCESS) + 20)
        self._name_width = 0
        self._value_min = font.measure("4294967295 (0xFFFFFFFF)") + 20
        frame.pack(side="top", fill="both", expand=True)
        self.tree.bind("<<TreeviewOpen>>", self._opened)
        self.tree.bind("<<TreeviewSelect>>", self._selected)
        self.tree.bind("<Double-1>", self._edit)
        self.tree.bind("<Configure>", self._fit, add="+")
        self._files: dict[str, eds.EdsFile] = {}  # the offline choices, one per firmware
        self._source: tuple | None = None  # (dictionary, driver file, catalog) the rows were built from
        self._order: list[Row] = []
        self._rows: dict[str, Row] = {}
        self._data: dict[str, bytes | BaseException] = {}  # what each row's last read gave
        self._wanted: dict[str, eds.OdEntry] = {}  # rows the next read job takes, in the order asked
        self._reading = False  # the page's one read job is queued or running
        self._retry: str | None = None
        self._tree_gen = 0  # counts refresh(): a job started for an earlier tree ends and shows nothing
        self._hide_gen = 0
        self._edit_row = ""  # a row whose keypad or ObjectDialog opens once its value has been read again
        self._tick_job = None
        self._failed_reads = 0
        self._round_read = False  # a job of the round in progress read a value
        master.bind("<<NotebookTabChanged>>", lambda _e: self.shown() or self._hidden(), add="+")
        self.refresh()

    # ------------------------------------------------------------------ what the tree shows
    def on_connected(self, motor):
        super().on_connected(motor)
        self.app.show_od(uart=not self.app.controller.can_frames)
        self.refresh()
        self._failed_reads = 0
        if self._tick_job is None:
            self._tick_job = self.after(REFRESH_MS, self._tick)

    def on_disconnected(self):
        self._cancel_tick()
        super().on_disconnected()
        self.app.show_od()
        self.refresh()

    def refresh(self):
        """Fill the tree for the connected drive, or for the offline choice. While the tab is off (檢視 → OD
        not ticked, or a UART link) nothing is loaded."""
        self._tree_gen += 1
        self._wanted.clear()
        self._edit_row = ""
        self._data = {}
        m = self.motor
        if not self.app.od_var.get() or (m is not None and not self.app.controller.can_frames):
            self._show(None, None, None)
        elif m is None:
            self._show_offline()
        else:
            firmware = m.identity.firmware_version
            file = eds.eds_file_for(firmware)
            self.eds_box.configure(values=[], state="normal")
            self.eds_box.set("" if file is None else file_label(file))
            self.eds_box.configure(state="disabled")
            if file is not None:  # the next offline view shows this drive's dictionary
                self.app.settings["offline_eds"] = file_label(file)
            self._show(file, m.driver, m.catalog, missing=file is None)
            log.info("od", node=m.node, firmware=firmware, eds=None if file is None else file.source)

    def _show_offline(self):
        found = eds.scan()
        if found.problems:
            log.info("eds", problems=found.problems)
        self._files = {}
        for file in found.files:  # of two variants the first, as eds.eds_file_for() takes it
            self._files.setdefault(file_label(file), file)
        labels = list(self._files)
        wanted = self.app.settings.get("offline_eds")
        self.eds_box.configure(values=labels, state="readonly")
        self.eds_box.set(wanted if wanted in labels else labels[0] if labels else "")
        self._offline_picked()

    def _offline_picked(self):
        if self.motor is not None:
            return
        self._data = {}
        file = self._files.get(self.eds_box.get())
        if file is None:
            self._show(None, None, None)
            return
        self.app.settings["offline_eds"] = self.eds_box.get()
        driver = catalog = None
        # names from the parameter file of the same firmware, when there is one
        file_set = self.app.pages["params"].offline_file_set(file.model, file.version)
        if file_set is not None:
            try:
                driver = _load(file_set)
            except Exception as exc:  # the 參數 page shows why; the EDS names remain here
                log.info("od", file=file.source, parameter_file_error=f"{type(exc).__name__}: {exc}")
            else:
                catalog = build_catalog(driver, load_params())
        self._show(file, driver, catalog)

    def _show(self, file, driver, catalog, missing: bool = False):
        # the search may have detached rows: sub-indexes go first, then the objects and a message row
        self.tree.delete(*(r.iid for r in self._order if r.parent))
        self.tree.delete(*(r.iid for r in self._order if not r.parent))
        self.tree.delete(*self.tree.get_children())
        self._order, self._rows, self._source = [], {}, None
        self.desc.configure(text="")
        self.file_text.configure(text="")
        self._fit_bar()
        if missing:
            self.tree.insert("", "end", iid="no-eds", values=(T("此型號沒有 EDS 檔"), "", "", ""))
        if file is None:
            return
        dictionary = eds.load(file)
        if dictionary.problems:
            log.info("eds", file=file.source, problems=list(dictionary.problems))
        where = T("內建") if file.origin == "bundled" else T("外部")
        self.file_text.configure(text=f"{file.name}（{where}）")
        self._fit_bar()
        if not dictionary.objects:  # not an EDS text, or saved in another encoding: the log says why
            self.tree.insert("", "end", iid="no-eds", values=(T("EDS 檔無法讀取"), "", "", ""))
            return
        self._source = (dictionary, driver, catalog)
        self._name_rows(*self._source)
        for r in self._order:
            self.tree.insert(
                r.parent,
                "end",
                iid=r.iid,
                text=r.label,
                values=(r.name, r.type, access_text(r.access), ""),
                tags=self._tags(r),
            )
        self._filter()
        self._fit_names()

    def _name_rows(self, dictionary, driver, catalog):
        self._order = build_rows(dictionary, driver, catalog, self.app.locked_ids(catalog))
        self._rows = {r.iid: r for r in self._order}

    def _tags(self, r: Row) -> tuple[str, ...]:
        """ "link" on a row a double-click writes: a keypad row, or any writable object at access level 3."""
        writes = r.write_range is not None and self.app.access_level >= ENGINEER_LEVEL
        return ("link",) if r.param or writes else ()

    def rename(self):
        """After an access-level change: engineer-level names and the level-3 writable rows appear or go. Open
        objects and values stay."""
        if self._source is None:
            return
        self._name_rows(*self._source)
        for r in self._order:
            self.tree.set(r.iid, "name", r.name)
            self.tree.item(r.iid, tags=self._tags(r))
        self._filter()
        self._fit_names()
        self._show_desc()

    def _fit_names(self):
        font = tkfont.nametofont("TkDefaultFont")
        self._name_width = max(font.measure(n) for n in {r.name for r in self._order}) + 24
        self._fit()

    def _fit_bar(self, _event=None):
        """The EDS file name shows only while the bar has room for all of it."""
        bar = self.eds_box.master
        used = self.eds_box.winfo_x() + self.eds_box.winfo_width() + 10
        if self.file_text.cget("text") and bar.winfo_width() - used >= self.file_text.winfo_reqwidth():
            self.file_text.pack(side="left", padx=(10, 0))
        else:
            self.file_text.pack_forget()

    def _filter(self):
        """Attach the rows the search text shows, in dictionary order; the others stay in the tree, detached,
        with their values."""
        if not self._order:
            return
        shown = visible_rows(self._order, self.search.get())
        children: dict[str, list[str]] = {"": []}
        for r in self._order:
            if shown is None or r.iid in shown:
                children.setdefault(r.parent, []).append(r.iid)
        for r in self._order:
            if r.entry is None:
                self.tree.set_children(r.iid, *children.get(r.iid, ()))
        self.tree.set_children("", *children[""])

    def _fit(self, _event=None):
        """Name and value share the room the other columns leave: the name up to its longest text, the value
        the rest, and always wide enough for a 32-bit number so it stays in view (the line under the table
        shows the selected row in full). A window too narrow for that scrolls."""
        others = sum(self.tree.column(c, "width") for c in ("#0", "type", "access"))
        room = self.tree.winfo_width() - others - 4  # the widget's border: no scrollbar for those pixels
        name = max(160, min(self._name_width, room - self._value_min))
        self.tree.column("name", width=name)
        self.tree.column("value", width=max(self._value_min, room - name))

    def _show_value(self, iid: str, entry: eds.OdEntry):
        self.tree.set(iid, "value", value_text(entry, self._data[iid]))
        if (iid,) == self.tree.selection():
            self._show_desc()

    def _selected(self, _event=None):
        if self._edit_row not in self.tree.selection():
            self._edit_row = ""
        self._show_desc()
        self._read(self.tree.selection()[:1])

    def _show_desc(self):
        row = self._rows.get(next(iter(self.tree.selection()), ""))
        if row is not None:
            value = self.tree.set(row.iid, "value")
            self.desc.configure(text=f"{row.label}  {row.name}{'　' + value if value else ''}\n{row.detail}")

    # ------------------------------------------------------------------ reading
    def _opened(self, _event=None):
        iid = self.tree.focus()
        if iid in self._rows:
            self._read(self.tree.get_children(iid))

    def read_open(self):
        """重新讀取: every single-value object the tree shows and the sub-indexes of every open object (with a
        search text, the rows it shows)."""
        self._read(self._listed())

    def _listed(self) -> list[str]:
        tops = self.tree.get_children()
        return [
            *tops,
            *(sub for top in tops if self.tree.item(top, "open") for sub in self.tree.get_children(top)),
        ]

    def _tick(self):
        if self.motor is None:
            self._tick_job = None
            return
        self._tick_job = self.after(REFRESH_MS * (1 + self._failed_reads * 3), self._tick)
        if self.shown() and not self._reading and not self.app.stopping():
            self._read([iid for iid in self._listed() if self.tree.bbox(iid)])

    def _cancel_tick(self):
        if self._tick_job is not None:
            self.after_cancel(self._tick_job)
            self._tick_job = None

    def _read(self, iids):
        """Ask for these rows' values (write-only rows are skipped). The page has one read job at a time:
        rows asked for while it runs wait for the next one, so clicks never pile jobs up in the worker."""
        for iid in iids:
            entry = self._rows[iid].entry if iid in self._rows else None
            if entry is not None and entry.readable:
                self._wanted[iid] = entry
        self._start()

    def _start(self):
        """One worker job reads the waiting rows in order. An SDO abort is that row's value and the next row
        is still read. A silent drive ends the job at its first timeout (the status bar says so) and the
        rows still waiting are dropped; an emergency stop does the same. While a stop thread runs no job
        starts: the rows wait and are read after it. The job also ends when the tree
        was filled again (another axis, a disconnect, 檢視 → OD off): its values belong to the old tree;
        and when another tab comes to the front or the page closes: the rows it did not read are dropped.
        Motor.read_object takes no operation lock, so MIT frames are not held up."""
        m = self.motor
        if m is None or self._reading or not self._wanted:
            return
        if self.app.stopping():
            if self._retry is None:
                self._retry = self.app.after(100, self._retry_start)
            return
        batch, self._wanted = list(self._wanted.items()), {}
        self._reading = True
        tree, hides, stop = self._tree_gen, self._hide_gen, self.app.stop_gen
        got: dict[str, bytes | BaseException] = {}

        def read():
            for iid, entry in batch:
                if (
                    self._tree_gen != tree
                    or self._hide_gen != hides
                    or self.app.stop_gen != stop
                    or self.app.stopping()
                ):
                    return
                # one row first: a queue that is never empty must not starve the tab
                if got and self.app.worker.busy():
                    return
                try:
                    got[iid] = m.read_object(entry.index, entry.sub)
                except (SdoAbortError, SdoProtocolError) as exc:
                    got[iid] = exc
                except Exception as exc:
                    got[iid] = exc
                    raise

        def done(result):
            self._reading = False
            self._round_read = self._round_read or any(not isinstance(v, BaseException) for v in got.values())
            raised = isinstance(result, BaseException)
            cut = self._tree_gen != tree or self._hide_gen != hides or self.app.stop_gen != stop
            left: dict[str, eds.OdEntry] = {}
            if self._tree_gen == tree and self._hide_gen == hides:
                for iid, entry in batch:
                    if iid in got and iid in self._rows:
                        self._data[iid] = got[iid]
                        self._show_value(iid, entry)
                if raised or self.app.stop_gen != stop:
                    self._wanted.clear()
                    self._edit_row = ""
                else:
                    left = {iid: entry for iid, entry in batch if iid not in got}
                    self._wanted = {**left, **self._wanted}  # before the rows asked for meanwhile
                    if self._edit_row in got and self._edit_row not in self._wanted:
                        self._open_editor(m)  # still waiting: this job read the row before the double-click
            if raised or not (cut or left):  # one round may run as several jobs: count it once, at its end
                failed = raised or not self._round_read
                self._failed_reads = min(self._failed_reads + 1, 5) if failed else 0
            if raised or cut or not left:
                self._round_read = False
            self._start()  # rows asked for meanwhile, also those of the tree that replaced this job's  # rows asked for meanwhile, also those of the tree that replaced this job's

        self.app.worker.submit(read, done, done)

    def _retry_start(self):
        self._retry = None
        self._start()

    def _hidden(self):
        self._hide_gen += 1
        self._edit_row = ""

    def destroy(self):
        if self._retry is not None:
            self.app.after_cancel(self._retry)
            self._retry = None
        self._cancel_tick()
        self._hidden()
        self._wanted.clear()
        super().destroy()

    # ------------------------------------------------------------------ writing: the keypad or ObjectDialog
    def _edit(self, event=None):
        """<Double-1>: the row under the pointer (a double-click on a heading or below the rows is no row).
        A parameter or readable object row is read once more first, so the keypad or ObjectDialog starts from
        the value the drive has now."""
        iid = self.tree.identify_row(event.y) if event is not None else next(iter(self.tree.selection()), "")
        row = self._rows.get(iid)
        if row is None or row.entry is None:
            return  # an object with sub-indexes: the double-click opens or closes it
        self._edit_row = ""  # an earlier double-click whose read has not landed is given up
        m = self.motor
        catalog = (m.catalog or {}) if m is not None else {}
        if m is None:
            self.app.note(T("請先連線"))
        elif row.param is not None and row.param[0] in catalog:
            if self.app.pages["params"].may_edit(row.param[0], catalog[row.param[0]]):
                self._edit_row = row.iid
                self._read([row.iid])
        elif row.write_range is None:
            self.app.note(T("{o} 在 OD 分頁是唯讀。", o=row.label))
        elif not row.entry.readable:
            self._open_object(m, row, row.entry, row.write_range, None)
        elif not self._object_refused(m, row.label, row.entry):
            self._edit_row = row.iid
            self._read([row.iid])

    def _object_refused(self, m, label: str, entry: eds.OdEntry) -> bool:
        """True, with a status-bar line, when ObjectDialog must not open (asked at the double-click and again
        when the row's value has been read)."""
        if self.app.access_level < ENGINEER_LEVEL:
            self.app.note(T("{o}：存取等級 3 才能寫入。", o=label))
            return True
        if self.app.refuse_modal_while_mit(T("CANopen OD（物件字典）")):
            return True
        if _moves(entry) and self.app.refuse_beside_minimaster(T("CANopen OD（物件字典）"), box=False):
            return True
        reason = m.object_write_refusal(entry)
        if reason:
            log.info("object write refused", node=m.node, object=label, reason=reason)
            self.app.note(T("{o} 不能寫入：{e}", o=label, e=reason), theme.DANGER)
        return bool(reason)

    def _open_object(self, m, row: Row, entry: eds.OdEntry, bounds: tuple[int, int], current: int | None):
        if self._object_refused(m, row.label, entry):
            return
        tree = self._tree_gen
        ObjectDialog(
            self.app,
            m,
            row,
            entry,
            bounds,
            current,
            lambda result: self._object_written(m, row, entry, result, tree),
        )

    def _object_written(self, m, row: Row, entry: eds.OdEntry, result: Written | ReadbackDiffers, tree: int):
        """ObjectDialog's write went through: the row shows what the drive read back, unless the tree was
        filled again meanwhile (another axis, a disconnect). A read-back that differs is not a failed write:
        the row is read again to show what the drive holds."""
        same = self.motor is m and self._tree_gen == tree
        if isinstance(result, ReadbackDiffers):
            self.app.note(T("{o} 已寫入，但讀回不符：{e}", o=row.label, e=brief(result.error)), theme.DANGER)
            if same:
                self._read([row.iid])
            return
        if result.back is None:
            self.app.note(T("{o} 已寫入", o=row.label), theme.OK)
            return
        self.app.note(T("{o} 已寫入 {v}", o=row.label, v=result.back), theme.OK)
        if same:
            self._data[row.iid] = entry.encode(result.back).to_bytes(entry.size, "little")
            self._show_value(row.iid, entry)

    def _open_editor(self, m):
        """The double-clicked row was read again: the keypad for a parameter row, ObjectDialog for an object
        row. Neither when the read was refused (the abort is in the row), when the user has gone to another
        row or tab meanwhile, or when the drive's parameter file was changed and no longer has the parameter."""
        row, self._edit_row = self._rows.get(self._edit_row), ""
        data = None if row is None else self._data.get(row.iid)
        if row is None or row.entry is None or not isinstance(data, bytes):
            return
        if not self.shown() or self.tree.selection() != (row.iid,):
            return
        if row.param is None:
            if row.write_range is not None:
                current = row.entry.decode(data)
                bounds = row.write_range
                value = current if isinstance(current, int) else None
                self._open_object(m, row, row.entry, bounds, value)
            return
        if row.param[0] not in (m.catalog or {}):
            return
        self.app.pages["params"].edit(
            row.param[0],
            target=row.param[1],
            # a parameter is 16 bits unsigned, whatever type the EDS gives it
            current=int.from_bytes(data, "little") if len(data) == 2 else None,
            then=lambda pid, target, back: self._written(m, pid, target, back),
        )

    def _written(self, m, pid: str, target: str, back: int):
        """The keypad wrote to `m` and read back: show it in the row of the target it wrote."""
        index, sub = ParamId.parse(pid).address(target)
        row = self._rows.get(f"{index:04X}:{sub:02X}")
        if self.motor is not m or row is None or row.entry is None:
            return
        self._data[row.iid] = back.to_bytes(2, "little")
        self._show_value(row.iid, row.entry)


class ObjectDialog(tk.Toplevel):
    """The value of one object, decimal or 0x hex, for Motor.write_object. Between OK and the download the
    access level, the controls, the axis and a stop can change: the axis and the stop are checked here before
    and after the confirm, everything is checked again by Motor under its lock at the download."""

    def __init__(
        self, app, m, row: Row, entry: eds.OdEntry, bounds: tuple[int, int], current: int | None, on_written
    ):
        super().__init__(app)
        self.app, self.motor, self.row, self.entry, self.on_written = app, m, row, entry, on_written
        self.bounds = bounds
        self.stops = app.stops_for(m)
        self.net_io_stops = app.net_io_stop_count(m.node)  # 全部取消 stops only Net IO X
        self.title(f"{row.label}  {row.name}")
        self.resizable(False, False)
        self.configure(background=theme.BG)
        box = ttk.Frame(self, padding=14)
        box.pack()
        low, high = bounds
        lines = [
            (T("資料型別"), f"{row.type}　{low}～{high}"),
            (T("存取"), access_text(row.access)),
            (T("目前數值"), "—" if current is None else str(current)),
        ]
        for r, (label, text) in enumerate(lines):
            ttk.Label(box, text=label).grid(row=r, column=0, sticky="w", pady=3)
            ttk.Label(box, text=text).grid(row=r, column=1, sticky="w", padx=8)
        self.value = tk.StringVar(value="" if current is None else str(current))
        field = ttk.Entry(box, textvariable=self.value, width=16)
        ttk.Label(box, text=T("寫入數值")).grid(row=len(lines), column=0, sticky="w", pady=(10, 0))
        field.grid(row=len(lines), column=1, sticky="w", padx=8, pady=(10, 0))
        field.bind("<Return>", lambda _e: self._ok())
        buttons = ttk.Frame(box)
        buttons.grid(row=len(lines) + 1, column=0, columnspan=2, sticky="e", pady=(12, 0))
        ttk.Button(buttons, text=T("取消"), command=self.destroy).pack(side="right", padx=(6, 0))
        ttk.Button(buttons, text=T("寫入"), style="Accent.TButton", command=self._ok).pack(side="right")
        theme.center(self, app)
        theme.modal(self, app)
        field.focus_set()

    def _ok(self):
        app, m, row, entry, title = self.app, self.motor, self.row, self.entry, self.title()
        try:
            value = int(self.value.get().strip(), 0)
        except ValueError:
            app.error(title, T("請輸入整數（十進位，或 0x 開頭的十六進位）"), parent=self)
            return
        low, high = self.bounds
        if not low <= value <= high:
            app.error(
                title, T("{v} 超出 {t} 的範圍 {lo}～{hi}", v=value, t=row.type, lo=low, hi=high), parent=self
            )
            return
        is_stop = object_is_stop(entry.index, entry.encode(value))
        if self._gone(is_stop):
            return
        route, moves = object_route(entry.index), _moves(entry)
        text = f"Node {m.node}\n\n" + T(
            "寫入 {o} {n} = {v}（0x{h:X}）？", o=row.label, n=row.name, v=value, h=entry.encode(value)
        )
        if moves:
            text += "\n\n" + T("此物件可能讓馬達運轉或出力。")
        answer = app.ask(title, text, parent=self, icon="warning")
        log.info("confirm", what="object write", node=m.node, object=row.label, value=value, answer=answer)
        if not answer or self._gone(is_stop):
            return
        self.destroy()
        if moves and not is_stop and app.refuse_beside_minimaster(title, box=False):
            return
        release = (
            app.cia402.page.hold_for_od_write() if route is ObjectPath.CIA402 else (lambda _result=None: None)
        )

        def write() -> Written | ReadbackDiffers:
            log.info("object write", node=m.node, object=row.label, value=value)
            try:
                return Written(m.write_object(entry, value, confirm=True, stop=self._stopped))
            except ReadbackMismatchError as exc:
                return ReadbackDiffers(exc)

        def written(result: Written | ReadbackDiffers) -> None:
            release()
            self.on_written(result)

        overtakes_the_queue = object_is_cia402_stop(entry.index, entry.encode(value))
        if overtakes_the_queue:
            app.count_stop(m)  # an Enable or Move confirmed earlier and still queued must not run after it
        app.run(
            write,
            written,
            T("寫入 {o}", o=row.label),
            keep=is_stop,
            on_error=release,
            writes_params=True,
            now=overtakes_the_queue,
        )

    def _stopped(self) -> bool:
        """A stop for this axis since the dialog opened. For 3014h also a Net IO stop (全部取消, MIT Disable)
        counted, pending or still running: its X = 0 may go out before this X."""
        app, m = self.app, self.motor
        net_io = object_route(self.entry.index) is ObjectPath.NET_IO
        return app.stops_for(m) != self.stops or (
            net_io and (app.net_io_stopping(m.node) or app.net_io_stop_count(m.node) != self.net_io_stops)
        )

    def _gone(self, is_stop: bool) -> bool:
        stopped = not is_stop and self._stopped()
        if self.motor is self.app.motor and not stopped:
            return False
        self.app.warn(self.title(), T("目前軸已切換或已按停止，{o} 未寫入。", o=self.row.label), parent=self)
        self.destroy()
        return True
