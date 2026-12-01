"""The OD tab (檢視 → OD): the CANopen object dictionary of the drive, from its EDS file (dexmart.eds). One row
per object, the sub-indexes under it. Values are read when an object is opened, never all at once.

This page sends SDO uploads only. A double-click on an EEP or RAM parameter (eds.writable_parameter) opens the
參數 page's keypad, which owns every write rule; every other row is read-only here."""

import re
import tkinter as tk
from dataclasses import dataclass
from tkinter import font as tkfont
from tkinter import ttk

from dexmart import eds
from dexmart.catalog import build_catalog
from dexmart.driverlist import _load
from dexmart.errors import SdoAbortError, SdoProtocolError
from dexmart.models import load_params
from dexmart.params import ParamId, parameter_at

from . import log, theme
from .i18n import T
from .pages import Page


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
            rows.append(Row(iid, parent, label, name, e.type_name, e.access, detail, e, param))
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
        self._edit_row = ""  # a parameter row whose keypad opens once its value has been read again
        self.refresh()

    # ------------------------------------------------------------------ what the tree shows
    def on_connected(self, motor):
        super().on_connected(motor)
        self.app.show_od(uart=not self.app.controller.can_frames)
        self.refresh()

    def on_disconnected(self):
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
                values=(r.name, r.type, r.access, ""),
                tags=("link",) if r.param else (),
            )
        self._filter()
        self._fit_names()

    def _name_rows(self, dictionary, driver, catalog):
        self._order = build_rows(dictionary, driver, catalog, self.app.locked_ids(catalog))
        self._rows = {r.iid: r for r in self._order}

    def rename(self):
        """After an access-level change: engineer-level names appear or go. Open objects and values stay."""
        if self._source is None:
            return
        self._name_rows(*self._source)
        for r in self._order:
            self.tree.set(r.iid, "name", r.name)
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
        tops = self.tree.get_children()
        self._read(
            [
                *tops,
                *(sub for top in tops if self.tree.item(top, "open") for sub in self.tree.get_children(top)),
            ]
        )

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
        was filled again (another axis, a disconnect, the tab hidden): its values belong to the old tree.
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
        tree, stop = self._tree_gen, self.app.stop_gen
        got: dict[str, bytes | BaseException] = {}

        def read():
            for iid, entry in batch:
                if self._tree_gen != tree or self.app.stop_gen != stop or self.app.stopping():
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
            if self._tree_gen == tree:
                for iid, entry in batch:
                    if iid in got and iid in self._rows:
                        self._data[iid] = got[iid]
                        self._show_value(iid, entry)
                if isinstance(result, BaseException) or self.app.stop_gen != stop:
                    self._wanted.clear()
                    self._edit_row = ""
                else:
                    left = {iid: entry for iid, entry in batch if iid not in got}
                    self._wanted = {**left, **self._wanted}  # before the rows asked for meanwhile
                    if self._edit_row in got and self._edit_row not in self._wanted:
                        self._open_keypad(m)  # still waiting: this job read the row before the double-click
            self._start()  # rows asked for meanwhile, also those of the tree that replaced this job's

        self.app.worker.submit(read, done, done)

    def _retry_start(self):
        self._retry = None
        self._start()

    def destroy(self):
        if self._retry is not None:
            self.app.after_cancel(self._retry)
            self._retry = None
        super().destroy()

    # ------------------------------------------------------------------ writing: the 參數 page's keypad only
    def _edit(self, event=None):
        """<Double-1>: the row under the pointer (a double-click on a heading or below the rows is no row).
        A parameter row is read once more first, so the keypad starts from the value the drive has now."""
        iid = self.tree.identify_row(event.y) if event is not None else next(iter(self.tree.selection()), "")
        row = self._rows.get(iid)
        if row is None or row.entry is None:
            return  # an object with sub-indexes: the double-click opens or closes it
        self._edit_row = ""  # an earlier double-click whose read has not landed is given up
        m = self.motor
        catalog = (m.catalog or {}) if m is not None else {}
        if m is None:
            self.app.note(T("請先連線"))
        elif row.param is None or row.param[0] not in catalog:
            self.app.note(T("{o} 在 OD 分頁是唯讀。", o=row.label))
        elif self.app.pages["params"].may_edit(row.param[0], catalog[row.param[0]]):
            self._edit_row = row.iid
            self._read([row.iid])

    def _open_keypad(self, m):
        """The double-clicked row was read again. No keypad when the read was refused (the abort is in the
        row), when the user has gone to another row or tab meanwhile, or when the drive's parameter file was
        changed and no longer has the parameter."""
        row, self._edit_row = self._rows.get(self._edit_row), ""
        data = None if row is None else self._data.get(row.iid)
        if row is None or row.param is None or not isinstance(data, bytes):
            return
        if not self.shown() or self.tree.selection() != (row.iid,) or row.param[0] not in (m.catalog or {}):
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
