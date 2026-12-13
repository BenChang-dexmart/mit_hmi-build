import math
import time
import tkinter as tk
from tkinter import filedialog, ttk

from dexmart.driverlist import FileSet
from dexmart.errors import (
    SafetyError,
)
from dexmart.motor import NODE_ID_PARAM
from dexmart.params import LIMIT_TABLES
from dexmart.snapshot import Snapshot, load_snapshot_columns, save_pelb

from . import log, theme
from .calc_dialog import CalcDialog
from .i18n import T
from .page_base import _PID, Page, _desc_box, _group_title, _stripe, offline_files
from .param_search import param_matches
from .worker import JobCancelled, brief


class ParamsPage(Page):
    """Parameters of the current axis. Offline (no connection) a parameter file can be picked to see every row:
    every drive column (value, default, max, min, Ram) shows ？. Offline nothing is written or read."""

    def __init__(self, master, app):
        super().__init__(master, app)
        self.offline_catalog = None  # {pid: Entry} built from the picked file while not connected
        self.offline_groups: dict[int, str] = {}
        self.offline_driver = None
        self.offline_bar = ttk.Frame(self, padding=(0, 0, 0, 4))
        ttk.Label(self.offline_bar, text=T("離線檢視（未連線）：參數檔")).pack(side="left")
        self.offline_box = ttk.Combobox(self.offline_bar, state="readonly", width=34)
        self.offline_box.pack(side="left", padx=(6, 0))
        self.offline_box.bind("<<ComboboxSelected>>", lambda _e: self._offline_picked())
        self.offline_note = ttk.Label(self.offline_bar, text="", style="Muted.TLabel")
        self.offline_note.pack(side="left", padx=(10, 0))
        self._offline_files: dict[str, FileSet] = {}
        self.tree = theme.table(
            self,
            [
                ("addr", T("位址"), 70, False),
                ("id", "ID", 64, False),
                ("name", T("參數"), 340, True),
                ("eep", T("數值"), 80, False),
                ("default", T("預設值"), 80, False),
                ("max", T("最大值"), 80, False),
                ("min", T("最小值"), 80, False),
                ("ram", "Ram", 80, False),
            ],
        )
        self.desc = _desc_box(self)
        self.desc.pack(side="bottom", fill="x", pady=(4, 0))
        self.tree.frame.pack(side="top", fill="both", expand=True)
        self.search = tk.StringVar()
        self._matches: list[str] = []  # ids of the rows with the "match" tag, in table order
        self._cur = -1  # index in _matches of the selected match
        self.search_bar = ttk.Frame(self, padding=(0, 0, 0, 4))
        ttk.Label(self.search_bar, text=T("搜尋")).pack(side="left")
        self.search_entry = ttk.Entry(self.search_bar, textvariable=self.search, width=28)
        self.search_entry.pack(side="left", padx=(6, 0))
        self.search_count = ttk.Label(self.search_bar, text="", width=8)
        self.search_count.pack(side="left", padx=(8, 0))
        self.search_prev = ttk.Button(self.search_bar, text="▲", width=3, command=lambda: self._step(-1))
        self.search_prev.pack(side="left", padx=(4, 0))
        self.search_next = ttk.Button(self.search_bar, text="▼", width=3, command=lambda: self._step(1))
        self.search_next.pack(side="left", padx=(4, 0))
        self.search_bar.pack(side="top", fill="x", before=self.tree.frame)
        self.search.trace_add("write", lambda *_: self._rematch(jump=True))
        for key in ("<Return>", "<KP_Enter>"):
            self.search_entry.bind(key, lambda _e: self._step(1))
            self.search_entry.bind("<Shift-" + key[1:], lambda _e: self._step(-1))
        # no "break": the app-wide Esc emergency stop (bind_all) still runs; clearing waits for idle, so the stop goes first
        self.search_entry.bind("<Escape>", lambda _e: self.after_idle(lambda: self.search.set("")), add="+")
        self._show_offline()
        self.tree.bind("<<TreeviewSelect>>", self._show_desc)
        self.tree.bind("<Double-1>", self._edit)
        self.hold = tk.BooleanVar(value=False)
        self.interval = tk.DoubleVar(value=2.0)
        self.values: dict[str, dict[str, int]] = {}
        self._job = None
        self._pending = False

    def _show_offline(self):
        """Offline bar and table; the last picked file (settings 'offline_file') is shown again."""
        self.offline_bar.pack(side="top", fill="x", before=self.search_bar)
        self._offline_files, problem = offline_files()
        labels = list(self._offline_files)
        self.offline_box.configure(values=labels)
        # the part before the bracket: the word in the bracket follows the interface language
        wanted = (self.app.settings.get("offline_file") or "").split("（")[0]
        pick = next((x for x in labels if x.split("（")[0] == wanted), labels[0] if labels else "")
        self.offline_box.set(pick)
        self.offline_note.configure(text=problem)
        if pick:
            self._offline_picked()

    def _offline_picked(self):
        from dexmart.catalog import build_catalog
        from dexmart.driverlist import _load
        from dexmart.params import load_params

        label = self.offline_box.get()
        try:
            driver = _load(self._offline_files[label])
        except Exception as exc:
            self.offline_catalog, self.offline_groups, self.offline_driver = None, {}, None
            self.offline_note.configure(text=brief(exc))
        else:
            self.offline_catalog = build_catalog(driver, load_params())
            self.offline_groups = driver.groups
            self.offline_driver = driver
            self.offline_note.configure(text="")  # the manual (3.5) explains the ？ cells
            self.app.settings["offline_file"] = label
        if self.motor is None:
            self._fill()
            for key in ("monitor", "diag"):
                if key in self.app.pages:
                    self.app.pages[key].show_offline()

    def show_offline_file(self, key: tuple[str, str, int]):
        """Offline view: show the file (model, fw, version), as picked in 進階設定 → 驅動器型號."""
        for label, fs in self._offline_files.items():
            if (fs.model, fs.fw, fs.version) == key:
                self.offline_box.set(label)
                self._offline_picked()
                return

    def _offline_mismatch_note(self, motor):
        """Connecting from the offline view: say so when the drive uses another parameter file than the one shown."""
        fs = self._offline_files.get(self.offline_box.get())
        d = motor.driver
        if fs is None or (d is not None and (d.model, d.fw, d.version) == (fs.model, fs.fw, fs.version)):
            return
        now = f"{d.model}{d.fw} V{d.version:04d}" if d else T("無（只能原始讀寫）")
        self.app.note(
            T(
                "離線檢視的參數檔是 {a}；Node {n} 用的是 {b}，已改用馬達的參數檔。",
                a=self.offline_box.get(),
                n=motor.node,
                b=now,
            )
        )

    def _catalog(self):
        if self.motor is not None:
            return self.motor.catalog
        return self.offline_catalog

    def on_connected(self, motor):
        was_offline = self.motor is None
        super().on_connected(motor)
        if was_offline:
            self._offline_mismatch_note(motor)
        d = motor.driver
        for label, fs in self._offline_files.items() if d is not None else ():
            if (fs.model, fs.fw, fs.version) == (d.model, d.fw, d.version):
                # the next offline view (disconnect, next start) shows this drive's file, not the first of the list
                self.app.settings["offline_file"] = label
        self.offline_bar.pack_forget()
        self.values = {}
        self._fill()
        m = motor

        def read_tables():
            return {t: m.read_all(t).values for t in LIMIT_TABLES}

        def done(values):
            if self.motor is not m:
                return
            if isinstance(
                values, JobCancelled
            ):  # dropped by an emergency stop: the columns must not stay empty
                self.after(1000, lambda: self.motor is m and self.app.worker.submit(read_tables, done, done))
                return
            if isinstance(values, BaseException):
                return
            self.values.update(values)
            self._update_cells(("default", "max", "min"))

        if m.catalog is not None:
            self.app.worker.submit(read_tables, done, done)
        self.read_all()
        if self._job is None:
            self._job = self.after(1000, self._tick)

    def on_disconnected(self):
        if self._job is not None:
            self.after_cancel(self._job)
            self._job = None
        super().on_disconnected()
        self.values = {}
        self.tree.delete(*self.tree.get_children())
        self._rematch()
        self._show_offline()

    def _fill(self):
        keep = self._matches[self._cur] if self._cur >= 0 else None
        self._fill_tree()
        self._rematch(keep)

    def _fill_tree(self):
        self.tree.delete(*self.tree.get_children())
        m = self.motor
        if m is None:
            self._fill_offline()
            return
        if m.catalog is None:
            from dexmart.driverlist import EXTERNAL_DIR

            text = T(
                "此韌體（{fw}）沒有對應的參數檔；把 A_HMI 的 .mdi2／.ddi2 放到 {d} 後重新連線",
                fw=m.identity.firmware_version,
                d=EXTERNAL_DIR.resolve(),
            )
            self.tree.insert("", "end", iid="no-file", values=("", "", text), tags=("section",))
            return
        self._fill_rows(m.catalog, m.driver.groups if m.driver else {}, ("",) * 5)
        self._update_cells(("eep", "ram", "default", "max", "min"))

    def _fill_offline(self):
        if self.offline_catalog:
            self._fill_rows(self.offline_catalog, self.offline_groups, None)

    def _fill_rows(self, catalog, groups, cells):
        """Section rows and parameter rows. cells None (offline) shows ？ in every drive column."""
        group = None
        for pid, e in sorted(catalog.items()):
            g = int(pid[:2])
            if g != group:
                group = g
                self.tree.insert(
                    "", "end", iid=f"g{g}", values=("", "", _group_title(groups, g)), tags=("section",)
                )
            row = cells or ("？",) * 5
            name = (
                "-" if self.app.locked(e) else e.name
            )  # as A_HMI: an engineer-level row has no name at level 0
            self.tree.insert("", "end", iid=pid, values=(f"{e.eep_modbus:04X}h", f"{pid}:", name, *row))
        _stripe(self.tree)

    def _update_cells(self, columns):
        for col in columns:
            for pid, v in self.values.get(col, {}).items():
                if self.tree.exists(pid):
                    self.tree.set(pid, col, v)

    def _mark(self, pid: str, on: bool):
        if not self.tree.exists(pid):
            return
        tags = [t for t in self.tree.item(pid, "tags") if t != "match"]
        self.tree.item(pid, tags=[*tags, "match"] if on else tags)

    def _rematch(self, keep: str | None = None, jump: bool = False):
        """Tag the rows the search text finds. The selection moves only when the text changed (jump: first
        match) or after the rows were rebuilt (keep: the match that was selected); a periodic cell update
        never gets here."""
        for pid in self._matches:
            self._mark(pid, False)
        catalog = self._catalog() or {}
        found = param_matches(catalog, self.search.get(), self.app.locked_ids(catalog))
        self._matches = [pid for pid in found if self.tree.exists(pid)]
        for pid in self._matches:
            self._mark(pid, True)
        if not self._matches:
            self._cur = -1
            self.search_count.configure(text="0" if self.search.get().strip() else "")
        else:
            self._goto(self._matches.index(keep) if keep in self._matches and not jump else 0)

    def _goto(self, i: int):
        self._cur = i
        pid = self._matches[i]
        self.tree.selection_set(pid)
        self.tree.focus(pid)
        below = self.tree.next(pid)
        if below:  # see() alone leaves a row below the view cut off at the bottom edge
            self.tree.see(below)
        self.tree.see(pid)
        self.search_count.configure(text=f"{i + 1}／{len(self._matches)}")

    def _step(self, delta: int):
        if self._matches:
            self._goto((self._cur + delta) % len(self._matches))

    def _show_desc(self, _event=None):
        sel = self.tree.selection()
        catalog = self._catalog() or {}
        if not sel or sel[0] not in catalog:
            return
        e = catalog[sel[0]]
        if self.app.locked(e):
            self.desc.configure(text=f"{sel[0]}  " + T("此參數需要存取等級 3。"))
            return
        text = f"{sel[0]}  {e.name}\n{e.description}"
        if e.apply:
            text += "　" + T("（生效方式 {a}）", a=e.apply)
        self.desc.configure(text=text)

    def _edit(self, _event=None):
        sel = self.tree.selection()
        if not sel or self.app.require_motor() is None or sel[0] not in (self.motor.catalog or {}):
            return
        self.edit(sel[0])

    def may_edit(self, pid: str, info) -> bool:
        """False, and the user is told why, while MIT streams or when the parameter (`info`, its catalog row)
        needs access level 3."""
        if self.app.mit_active():  # the keypad and the level box are modal: they would hide the stop button
            log.info("refused while MIT", what="keypad", pid=pid)
            self.app.warn(T("參數"), T("MIT 控制執行中，請先停止再修改參數。"))
            return False
        if self.app.locked(info):
            self.app.require_level(pid)
            return False
        return True

    def edit(self, pid: str, target: str | None = None, current: int | None = None, then=None):
        """Open the keypad. The OD tab passes the table its row is in (`target`), the value it read there
        just before this call (`current`) and `then(pid, target, back)` to hear the write as this page does."""
        # the diagnosis page's parameter rows come here too
        if not self.may_edit(pid, self.motor.catalog[pid]):
            return
        if current is not None:
            self._written(pid, target, current)

        def written(*result):
            self._written(*result)
            if then is not None:
                then(*result)

        vals = {k: self.values.get(k, {}).get(pid) for k in ("eep", "default", "max", "min", "ram")}
        CalcDialog(self.app, pid, vals, written, target)

    def offline_file_set(self, model: str, version: int) -> FileSet | None:
        """The scanned parameter file whose Model + FW and version are these, or None (the OD tab's offline
        names: the folders are not scanned a second time)."""
        for fs in self._offline_files.values():
            if fs.model + fs.fw == model and fs.version == version:
                return fs
        return None

    def _written(self, pid, target, back):
        self.values.setdefault(target, {})[pid] = back
        if self.tree.exists(pid):
            self.tree.set(pid, target, back)

    def _tick(self):
        """RAM and EEP are re-read continuously while this page is shown (576 SDO reads, ~0.6 s per pass)."""
        if self.motor is None:
            self._job = None
            return
        if not self.hold.get() and self.shown():
            self.read_all()
        try:
            interval = max(1.0, float(self.interval.get()))
            interval = interval if math.isfinite(interval) else 2.0  # "inf" and "nan" are floats too
        except (tk.TclError, ValueError, OverflowError):
            interval = 2.0
        self._job = self.after(int(interval * 1000), self._tick)

    def read_all(self):
        m = self.motor
        if m is None or m.catalog is None or self._pending:
            return
        self._pending = True

        def read():
            return {t: m.read_all(t).values for t in ("ram", "eep")}

        def done(values):
            self._pending = False
            if isinstance(values, BaseException) or self.motor is not m:
                return  # shown in the status bar; the next pass retries
            self.values.update(values)
            self._update_cells(("ram", "eep"))

        self.app.worker.submit(read, done, done)

    # 檔案 menu (A_HMI §3.3, §3.4)
    def save_file(self):
        m = self.app.require_motor()
        if m is None:
            return
        path = filedialog.asksaveasfilename(
            title=T("參數另存為"),
            defaultextension=".PELB",
            filetypes=[(T("A_HMI 參數檔"), "*.PELB"), (T("JSON 快照"), "*.json")],
        )
        if not path:
            return

        def save():
            if path.lower().endswith(".json"):
                m.read_all("eep").save_json(path)
            else:
                save_pelb(path, m.read_pelb_columns())
            return path

        self.app.note(T("讀取參數中，請稍候…"), theme.MUTED)
        self.app.run(save, lambda p: self.app.info(T("參數另存為"), T("完成\n{p}", p=p)), T("參數另存為"))

    def open_file(self):
        path = filedialog.askopenfilename(
            title=T("開啟檔案"),
            filetypes=[
                (T("A_HMI 參數檔"), "*.PELB"),
                (T("JSON 快照"), "*.json"),
                (T("全部"), "*.*"),
            ],
        )
        if not path:
            return
        try:
            columns = load_snapshot_columns(path)
        except Exception as exc:
            self.app.error(T("開啟檔案"), str(exc))
            return
        FileWindow(self.app, path, columns)


class FileWindow(tk.Toplevel):
    """An opened parameter file (A_HMI §3.4): write one row, compare with the drive, write all to the drive."""

    def __init__(self, app, path, columns: dict[str, Snapshot]):
        super().__init__(app)
        self.app = app
        self.columns = columns
        self.motor = app.motor  # bound at open: a later axis switch must not redirect its writes
        offline = app.pages["params"].offline_box.get()
        self.title(
            f"{path}   Node {self.motor.node}"
            if self.motor
            else f"{path}   " + T("離線，參數檔：{f}", f=offline or "-")
        )
        self.geometry("980x600")
        self.configure(background=theme.BG)
        status = ttk.Frame(self, style="Status.TFrame", padding=(8, 3))
        status.pack(side="bottom", fill="x")
        self.status = ttk.Label(status, text="", style="Status.TLabel")
        self.status.pack(side="left")
        body = ttk.Frame(self, padding=6)
        body.pack(fill="both", expand=True)
        side = ttk.Frame(body, padding=(10, 0, 0, 0))
        side.pack(side="right", fill="y")
        self.drive_buttons = [
            ttk.Button(side, text=T("寫入驅動器"), command=self.write_all),
            ttk.Button(side, text=T("跟驅動器參數比較"), command=self.compare),
        ]
        for b in self.drive_buttons:
            b.pack(side="bottom", fill="x", pady=4)
        self.tree = theme.table(
            body,
            [
                ("addr", "Address", 70, False),
                ("id", "ID", 64, False),
                ("name", "Parameter", 300, True),
                ("eep", "Value", 80, False),
                ("default", "Def", 80, False),
                ("max", "Max", 80, False),
                ("min", "Min", 80, False),
                ("ram", "Ram", 80, False),
            ],
        )
        self.tree.frame.pack(side="left", fill="both", expand=True)
        self.tree.bind("<Double-1>", self._write_one)
        self._fill()
        self._sync_buttons()

    def _sync_buttons(self):
        """Both actions need a connection, and writing also needs an EEP column."""
        if not self.winfo_exists():
            return
        state = ["disabled"] if self.app.motor is None else ["!disabled"]
        self.drive_buttons[0].state(state if "eep" in self.columns else ["disabled"])
        self.drive_buttons[1].state(state)
        self.after(500, self._sync_buttons)

    def _bound_motor(self):
        """The motor this window was opened (or first used) with; None after an axis switch."""
        m = self.app.require_motor()
        if m is None:
            return None
        if self.motor is None:
            self.motor = m
            self.title(f"{self.title()}   Node {m.node}")
        if m is not self.motor:
            self.app.warn(
                T("開啟檔案"),
                T("這個參數檔視窗綁定 Node {n}；目前軸已切換，請切回或重新開啟檔案。", n=self.motor.node),
                parent=self,
            )
            return None
        return m

    def _fill(self, diff: set | None = None):
        diff = diff or set()
        self.tree.delete(*self.tree.get_children())
        m = self.app.motor
        self.shown_driver = m.driver if m else None
        params = self.app.pages["params"]
        catalog = (m.catalog if m else params.offline_catalog) or {}
        groups = (m.driver.groups if m.driver else {}) if m else params.offline_groups
        pids = sorted(set().union(*(snap.values for snap in self.columns.values())))
        group = None
        for pid in pids:
            g = int(pid[:2])
            if g != group:
                group = g
                self.tree.insert(
                    "", "end", iid=f"g{g}", values=("", "", _group_title(groups, g)), tags=("section",)
                )
            e = catalog.get(pid)
            name = ("-" if self.app.locked(e) else e.name) if e else ""
            row = [f"{e.eep_modbus:04X}h" if e else "", f"{pid}:", name]
            row += [
                self.columns[c].values.get(pid, "") if c in self.columns else ""
                for c in ("eep", "default", "max", "min", "ram")
            ]
            self.tree.insert("", "end", iid=pid, values=row)
        _stripe(self.tree)
        for pid in diff:
            if self.tree.exists(pid):
                self.tree.item(pid, tags=("diff",))

    def _refill_if_driver_changed(self, m) -> bool:
        if m.driver is self.shown_driver:
            return False
        self._fill()
        self.app.note(T("驅動器型號已變更，未寫入。"), theme.DANGER)
        return True

    def _write_one(self, _event):
        if "eep" not in self.columns:
            return
        if self.app.mit_active():  # the confirm is a box: it would hide the stop button
            self.app.warn(T("寫入驅動器"), T("MIT 控制執行中，請先停止再寫入參數。"))
            return
        pid = next(iter(self.tree.selection()), "")
        m = self._bound_motor()
        if m is None or not _PID.fullmatch(pid):
            return
        raw = self.columns["eep"].values.get(pid)
        if raw is None or not 1 <= int(pid[:2]) <= 9:
            return
        if self._refill_if_driver_changed(m):
            return
        driver = self.shown_driver
        if self.app.locked((m.catalog or {}).get(pid)):  # the same rule as the parameter page
            self.app.require_level(T("寫入 {pid}", pid=pid))
            return
        title, mit_only = T("寫入 {pid}", pid=pid), pid != "01-11"
        if self.app.refuse_while_controlled(title, m, mit_only=mit_only):
            return
        gen = self.app.stop_gen
        if not self.app.ask(
            T("寫入 {pid}: 數值", pid=pid), T("Node {n}：確定要寫入 {v} ?", n=m.node, v=raw), parent=self
        ):
            return
        if not self.app.still_free_after_confirm(title, m, gen, mit_only=mit_only):
            return
        self.app.run(
            lambda: m.write_raw(
                pid, raw, "eep", confirm=True, driver=driver, stop=lambda: self.app.stop_gen != gen
            ),
            lambda _r: (
                self.winfo_exists() and self.status.configure(text=T("{pid} 已寫入 {v}", pid=pid, v=raw))
            ),
            T("寫入 {pid}", pid=pid),
        )

    def compare(self):
        if self.app.mit_active():  # the result is a box: it would hide the stop button
            self.app.warn(T("跟驅動器參數比較"), T("MIT 控制執行中，請先停止再比較參數。"))
            return
        m = self._bound_motor()
        if m is None:
            return
        self.status.configure(text=T("進行中，請耐心等待…"))

        def read():  # PELB compares EEP and RAM. JSON compares the target recorded in the file.
            return {t: m.read_all(t) for t in self.columns if len(self.columns) == 1 or t in ("eep", "ram")}

        def done(drive):
            if not self.winfo_exists():  # the window was closed while the read ran
                return
            diff = set()
            for target, snap in drive.items():
                diff |= {pid for pid, _a, _b in snap.diff(self.columns[target]) if 1 <= int(pid[:2]) <= 9}
            self._fill(diff)
            self.status.configure(text=T("完成"))
            self.app.info(T("完成"), T("總共有 {n} 處不一樣", n=len(diff)), parent=self)

        self.app.run(read, done, T("跟驅動器參數比較"))

    def write_all(self):
        if "eep" not in self.columns:
            return
        title = T("將參數檔寫入驅動器")
        if self.app.mit_active():  # the confirm and the result are boxes: they would hide the stop button
            self.app.warn(title, T("MIT 控制執行中，請先停止再寫入參數。"))
            return
        m = self._bound_motor()
        if m is None or self._refill_if_driver_changed(m):
            return
        from .copy_params import motor_offset_ids, save_eep_backup

        if self.app.refuse_while_controlled(title, m):
            return
        snapshot = self.columns["eep"]
        values = snapshot.writable_values()
        notes = []
        file_id = values.get(NODE_ID_PARAM)
        if file_id is not None and (file_id or 1) != m.node:  # a file from another drive: keep this node's id
            del values[NODE_ID_PARAM]
            notes.append(
                T("參數檔的 09-19（Node ID）是 {v}，與 Node {n} 不同，不會寫入。", v=file_id, n=m.node)
            )
        driver = self.shown_driver
        catalog = m.catalog or {}
        # at level 3 too: this button has no per-row choice, and a reserved row is never chosen by default
        reserved = {pid for pid in values if pid in catalog and catalog[pid].unnamed}
        engineer = (self.app.locked_ids(catalog) & values.keys()) - reserved
        for pid in engineer | reserved:
            del values[pid]
        if engineer:
            notes.append(T("工程級參數 {k} 個不會寫入（需要存取等級 3）。", k=len(engineer)))
        if reserved:
            notes.append(T("參數檔標為保留的參數 {k} 個不會寫入。", k=len(reserved)))
        self.status.configure(text=T("讀取驅動器並備份中…"))
        stamp = time.strftime("%Y%m%d-%H%M%S")
        gen = self.app.stop_gen

        def failed(_exc):
            if self.winfo_exists():
                self.status.configure(text=T("未寫入"))

        def called_off() -> bool:
            """The read and the confirm box take seconds: a stop, a disconnect, a closed window or a control
            window that took the axis meanwhile all mean nothing is written."""
            if not self.winfo_exists():
                return True
            controller = self.app.controller
            gone = controller is None or controller.motors.get(m.node) is not m
            if gone or self.app.stop_gen != gen or self.app.refuse_while_controlled(title, m):
                self.status.configure(text=T("未寫入"))
                return True
            if self.app.mit_active():  # MIT started on another axis: the next box would hide its stop button
                self.app.warn(title, T("MIT 控制執行中，請先停止再寫入參數。"))
                self.status.configure(text=T("未寫入"))
                return True
            if self.app.locked_ids(m.catalog) & values.keys():  # the level dropped since the rows were chosen
                self.status.configure(text=T("存取等級已變更，未寫入。"))
                return True
            if m.driver is not driver:
                self.status.configure(text=T("驅動器型號已變更，未寫入。"))
                return True
            return False

        def write():
            if m.driver is not driver:
                raise SafetyError(T("驅動器型號已變更，未寫入。"))
            return m.write_many(
                values, "eep", confirm=True, stop=lambda: self.app.stop_gen != gen, driver=driver
            )

        def read():  # nothing is written without a backup of what the drive holds now
            before = m.read_all("eep")
            path = save_eep_backup(before, m.node, stamp)
            return before, path, m.check_many(values, "eep")

        def ready(result):
            before, path, refused = result
            if called_off():
                return
            skipped = [pid for pid in sorted(refused) if before.values.get(pid) != values[pid]]
            for pid in refused:
                del values[pid]
            not_sent = []
            if skipped:
                log.info("file write: rows not sent", node=m.node, rows={p: str(refused[p]) for p in skipped})
                not_sent.append(
                    T("驅動器或參數檔不接受的參數 {k} 個不會寫入：", k=len(skipped))
                    + "".join(f"\n{pid}：{brief(refused[pid])}" for pid in skipped[:8])
                    + ("\n" + "、".join(skipped[8:]) if len(skipped) > 8 else "")  # every id stays named
                )
            changed = sorted(pid for pid, v in values.items() if before.values.get(pid) != v)
            if not changed:
                self.status.configure(text=T("完成"))
                kept_back = notes + not_sent
                same = T("沒有要寫入的參數。") if kept_back else T("參數檔與驅動器相同，沒有要寫入的參數。")
                self.app.info(title, "\n\n".join([same, *kept_back]), parent=self)
                return
            lines = [
                T(
                    "Node {n}：將把 {k} 個與驅動器不同的參數寫入 EEP。\n寫入前的參數已備份到：\n{p}",
                    n=m.node,
                    k=len(changed),
                    p=path,
                )
            ]
            firmware = m.identity.firmware_version
            if snapshot.firmware and snapshot.firmware != firmware:
                lines.append(
                    T(
                        "參數檔的韌體是 {a}，驅動器是 {b}：不同韌體的參數可能不相容。",
                        a=snapshot.firmware,
                        b=firmware,
                    )
                )
            calibration = set(motor_offset_ids(m))  # once: it may read the firmware's file from disk
            own = [pid for pid in changed if pid in calibration]
            if own:
                lines.append(
                    T(
                        "包含這顆馬達自己的校正值（{l}）：參數檔如果來自別顆馬達，請按「否」。",
                        l=", ".join(own[:8]) + ("…" if len(own) > 8 else ""),
                    )
                )
            lines += notes + not_sent
            if not self.app.ask(title, "\n\n".join(lines), parent=self, icon="warning"):
                self.status.configure(text=T("未寫入"))
                return
            if called_off():  # the box runs the event loop: an Enable or a stop may have come in
                return
            self.status.configure(text=T("進行中，請耐心等待…"))

            self.app.run(
                write,
                done,
                T("寫入驅動器"),
                on_error=failed,
                writes_params=True,
            )

        def done(results):
            if not self.winfo_exists():
                return
            failed = [f"{r.id}: {r.error}" for r in results if r.status == "failed"]
            count = {k: sum(r.status == k for r in results) for k in ("written", "unchanged", "not_run")}
            summary = T(
                "已寫入 {w} 列，相同略過 {u} 列，未執行 {n} 列。",
                w=count["written"],
                u=count["unchanged"],
                n=count["not_run"],
            )
            self.status.configure(text=(T("寫入失敗") if failed else T("完成")) + "　" + summary)
            if failed:
                self.app.error(T("寫入驅動器"), "\n".join(failed) + "\n\n" + summary, parent=self)
            elif count["not_run"]:  # stopped part-way: the EEP now holds a mix of old and new values
                self.app.warn(
                    T("寫入驅動器"),
                    T("只寫入了一部分參數：驅動器的 EEP 現在是新舊混合。請再寫入一次，或開啟備份檔寫回。")
                    + "\n\n"
                    + summary,
                    parent=self,
                )
            else:
                self.app.info(T("提示資訊"), T("完成!\n驅動器需要重新上電才會生效"), parent=self)

        self.app.run(read, ready, T("寫入驅動器"), on_error=failed)
