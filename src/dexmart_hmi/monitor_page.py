import time
import tkinter as tk
from datetime import datetime
from tkinter import filedialog, ttk

from dexmart.errors import (
    SdoAbortError,
)

from . import theme
from .i18n import T
from .page_base import _OBJECT_MISSING, _UNKNOWN, Page, _no_data_file, _shown_driver, _stripe


# --------------------------------------------------------------------------- 監視資料 (A_HMI §4)
class MonitorPage(Page):
    def __init__(self, master, app):
        super().__init__(master, app)
        side = ttk.Frame(self, padding=(10, 0, 4, 0))
        side.pack(side="right", fill="y")
        box = ttk.LabelFrame(side, text=T("監視項目"), padding=10)
        box.pack(fill="x")
        self.kind = tk.StringVar(value="monitor")
        self.page = tk.StringVar(value="Page0")
        self.history = tk.StringVar(value="Alarm")
        self.page_box = ttk.Combobox(
            box, textvariable=self.page, values=["Page0"], state="readonly", width=11
        )
        self.user_box = ttk.Combobox(box, values=["User"], state="readonly", width=11)
        self.user_box.set("User")
        self.hist_box = ttk.Combobox(
            box,
            textvariable=self.history,
            values=["Alarm", "COM_Error"],
            state="readonly",
            width=11,
        )
        self.source_buttons = []
        sources = (
            ("Dynamic", "dynamic", self.page_box),
            ("Monitor", "monitor", self.user_box),
            (T("歷史紀錄"), "history", self.hist_box),
        )
        for r, (label, value, widget) in enumerate(sources):
            button = ttk.Radiobutton(
                box, text=label, variable=self.kind, value=value, command=self._source_changed
            )
            button.grid(row=r, column=0, sticky="w", pady=5)
            self.source_buttons.append(button)
            widget.grid(row=r, column=1, padx=(8, 0))
            widget.bind(
                "<<ComboboxSelected>>", lambda _e, v=value: (self.kind.set(v), self._source_changed())
            )
        self.hold = tk.BooleanVar(value=False)
        ttk.Checkbutton(box, text=T("暫停更新"), variable=self.hold).grid(
            row=3, column=0, columnspan=2, sticky="w", pady=(10, 0)
        )
        ttk.Label(box, text=T("實際更新週期")).grid(row=4, column=0, sticky="w", pady=(10, 0))
        self.period_label = ttk.Label(box, text="", style="Muted.TLabel")
        self.period_label.grid(row=4, column=1, sticky="w", padx=(8, 0), pady=(10, 0))
        self.hold.trace_add("write", lambda *_: self._reset_period())
        self.interval = tk.IntVar(value=app.settings.get("monitor_ms", theme.MONITOR_MS))
        logger = ttk.LabelFrame(side, text=T("數據紀錄器"), padding=10)
        logger.pack(side="bottom", fill="x", pady=(0, 4))
        self.log_btn = ttk.Button(logger, text=T("開始"), command=self.toggle_logger)
        self.log_btn.pack(ipady=8, fill="x")
        self.log_info = ttk.Label(logger, text="", style="Muted.TLabel", wraplength=theme.em(13))
        self.log_info.pack(anchor="w", pady=(6, 0))
        self.tree = theme.table(
            self,
            [
                ("addr", T("位址"), 70, False),
                ("key", T("代碼"), 70, False),
                ("name", T("項目"), 220, True),
                ("value", T("數值"), 90, False),
                ("desc", T("說明"), 520, True),
            ],
        )
        self.tree.frame.pack(side="left", fill="both", expand=True)
        self.tree.bind("<Double-1>", self._open_chart)
        self.readings: dict = {}
        self.items: dict = {}
        self.charts: dict = {}
        self._log_file = None
        self._log_rows = 0
        self._job = None
        self._pending = False
        self._due = False
        self._done_at: list[float] = []
        self._read_gen = 0
        self._backoff = 0
        self._dynamic_ok = False
        self.show_offline()

    def _use_driver(self, driver):
        pages = sorted(p for p in (driver.dynamic if driver else {}) if p <= 3)
        names = [f"Page{p}" for p in pages]
        self.page_box.configure(values=names)
        if names and self.page.get() not in names:
            self.page.set(names[0])
        groups = list(driver.monitor) if driver else []
        self.user_box.configure(values=groups or ["User"])
        self.user_box.set("User" if "User" in groups or not groups else groups[0])
        self.kind.set("monitor")
        self._source_changed()

    def show_offline(self):
        if self.motor is None:
            self._use_driver(_shown_driver(self))

    def on_connected(self, motor):
        super().on_connected(motor)
        self._dynamic_ok = False  # Dynamic writes RAM 09-17: ask again for every axis
        self._use_driver(motor.driver)
        self.follow_page(motor)  # a window opened later starts on the page the axis already shows
        self._backoff = 0
        if self._job is None:
            self._tick()

    def on_disconnected(self):
        if self._job is not None:
            self.after_cancel(self._job)
            self._job = None
        self._stop_logger()
        for chart in list(self.charts.values()):
            chart._close()
        self._read_gen += 1
        self._reset_period()
        self.show_unknown()
        super().on_disconnected()
        if self.tree.exists("no-ddi2"):
            self.show_offline()

    def follow_page(self, m) -> None:
        """驅動器資料 changed m's page: the page box shows m.dynamic_page (A_HMI keeps one page index for
        Dynamic and HWInfor). A page Dynamic does not list ends Dynamic, which could not read it."""
        page = m.dynamic_page
        if m is not self.motor or page is None or self.page.get() == f"Page{page}":
            return
        if f"Page{page}" not in self.page_box.cget("values"):
            if self.kind.get() == "dynamic":
                self.kind.set("monitor")
                self._source_changed()
            return
        self.page.set(f"Page{page}")
        if self.kind.get() == "dynamic":
            self._source_changed()

    def _source_changed(self):
        self._stop_logger()  # columns would shift
        self._backoff = 0
        if self.kind.get() == "dynamic" and not self._dynamic_ok and self.motor is not None:
            if self.app.mit_active():
                self.app.warn("Dynamic", T("MIT 控制執行中，請先停止再切換到 Dynamic。"))
                self.kind.set("monitor")
            elif self.app.confirm("Dynamic", T("讀 Dynamic 頁會寫 RAM 09-17（選頁）。繼續？")):
                self._dynamic_ok = True
            else:
                self.kind.set("monitor")
        if self.kind.get() == "dynamic" and self.motor is not None:
            self.motor.dynamic_page = int(self.page.get()[4:] or 0)
            theme.follow_dynamic_page(self.app, self.motor)
        self._read_gen += 1
        self.tree.delete(*self.tree.get_children())
        driver = _shown_driver(self)
        items = []
        if driver is not None:
            kind = self.kind.get()
            if kind == "monitor":
                items = driver.monitor.get(self.user_box.get(), [])
            elif kind == "dynamic":
                items = driver.dynamic.get(int(self.page.get()[4:] or 0), [])
            elif self.history.get() == "Alarm":
                items = driver.alarm_history
            else:
                items = driver.com_error_history
        self.items = {i.key: i for i in items}
        if self.motor is None and driver is not None and not _no_data_file(self.tree, driver, (2,)):
            self.show_unknown()
        self.restart_ticks()  # a slow backoff tick would leave the cleared table empty

    def _reader(self):
        m, kind = self.motor, self.kind.get()
        if kind == "monitor":
            group = self.user_box.get()
            return lambda: m.read_monitor(group=group)
        if kind == "dynamic":  # the page is m.dynamic_page when the job runs: a page change may run first
            app, gen = self.app, self.app.stop_gen
            return lambda: m.read_dynamic(stop=lambda: app.stop_gen != gen)
        hist = self.history.get()
        if hist == "Alarm":
            return m.read_alarm_history
        return m.read_com_error_history

    def refresh(self):
        if self.motor is None or self._pending or _no_data_file(self.tree, self.motor.driver, (2,)):
            return
        if self.kind.get() == "dynamic" and not self._dynamic_ok:
            return  # the RAM 09-17 confirm box is still open; its event loop runs this poll
        reader = self._reader()
        self._pending = True
        gen = self._read_gen

        def done(result):
            self._pending = False
            due, self._due = self._due, False
            if self._read_gen != gen:
                if due and not self.hold.get() and not self.app.stopping():
                    self.refresh()  # the new source's own tick found this stale read running: it is that read
                return
            if isinstance(result, SdoAbortError) and result.code == _OBJECT_MISSING:
                self._backoff = 5
                self._reset_period()
                self._show_not_provided()
                return
            if isinstance(result, BaseException):
                self._backoff = min(self._backoff + 1, 5)  # keep trying, slower, until the link answers
                self._reset_period()
                self.show_unknown()
                return
            self._backoff = 0
            self.readings = result
            self._show(result)
            self._note_period()
            if due:
                self._catch_up()

        self.app.worker.submit(reader, done, done)

    def _catch_up(self):
        """A tick came while the last read ran: read again now, unless that would put a read ahead of a stop or
        another job (the next tick reads then)."""
        if not self.hold.get() and not self.app.motion_active() and not self.app.worker.busy():
            self.refresh()

    def restart_ticks(self):
        """The interval or the source changed: forget the old period and tick now, not after the old wait."""
        self._reset_period()
        if self._job is not None:
            self.after_cancel(self._job)
            self._tick()

    def _note_period(self):
        self._done_at = [*self._done_at[-7:], time.monotonic()]
        if len(self._done_at) > 1:
            ms = (self._done_at[-1] - self._done_at[0]) / (len(self._done_at) - 1) * 1000
            self.period_label.configure(text=f"{ms:.0f} ms")

    def _reset_period(self):
        self._done_at = []
        self._due = False
        self.period_label.configure(text="")

    def _show_not_provided(self):
        if self.tree.exists("not-provided"):
            return
        self.tree.delete(*self.tree.get_children())
        controller = self.app.controller
        if controller is not None and controller.can_frames:
            text = T("此驅動器韌體經 CAN 不提供這組監視（物件不存在）；請改用 UART 連線讀取")
        else:
            text = T("此驅動器韌體不提供這組監視（物件不存在）")
        self.tree.insert("", "end", iid="not-provided", values=("", "", text, "", ""), tags=("section",))

    def show_unknown(self):
        if self.tree.exists("not-provided"):
            self.tree.delete("not-provided")
        if self.tree.exists("no-ddi2"):
            return
        missing = [(key, i) for key, i in self.items.items() if not self.tree.exists(key)]
        for key, i in missing:
            self.tree.insert(
                "", "end", iid=key, values=(f"{i.modbus:04X}h", key, i.name, _UNKNOWN, i.description)
            )
        if missing:
            _stripe(self.tree)
        for iid in self.tree.get_children():
            self.tree.set(iid, "value", _UNKNOWN)

    def _show(self, readings):
        new = False
        for key, r in readings.items():
            item = self.items.get(key)
            addr = f"{item.modbus:04X}h" if item else ""
            row = (addr, key, r.name, r.value, r.description)
            if self.tree.exists(key):
                self.tree.item(key, values=row)
            else:
                self.tree.insert("", "end", iid=key, values=row)
                new = True
        unread = [iid for iid in self.tree.get_children() if iid not in readings]
        self.tree.delete(*unread)
        if new or unread:
            _stripe(self.tree)
        for key, chart in list(self.charts.items()):
            r = readings.get(key)
            if r is not None:
                chart.add(r.value)
        if self._log_file is not None:  # A_HMI §4.6: sample time, then Data01..DataN, tab-separated text
            now = datetime.now()
            row = [f"{now:%Y/%m/%d}", f"{now:%H:%M:%S}.{now.microsecond // 1000:03d}"]
            row += [str(r.value) for r in readings.values()]
            self._log_file.write("\t".join(row) + "\n")
            self._log_rows += 1
            self.log_info.configure(text=T("已紀錄 {n} 筆", n=self._log_rows))

    def _tick(self):
        """Runs from connect to disconnect. SDO polling also resets the drive's 05-23 CAN timeout."""
        if self.motor is None:
            self._job = None
            return
        if not self.hold.get():
            if self._pending:
                self._due = True
            self.refresh()
        try:
            interval = min(int(self.interval.get()), 5000)
        except (tk.TclError, ValueError, OverflowError):
            interval = theme.MONITOR_MS
        floor = theme.MONITOR_MOTION_MS if self.app.motion_active() else theme.MONITOR_MIN_MS
        self._job = self.after(max(floor, interval) * (1 + self._backoff * 3), self._tick)

    def clear_history(self, kind: str = ""):
        """kind "alarm" (Alarm and 1003h), "com" (COM_Error) or "" (all three). No access level (A_HMI)."""
        title, text = {
            "alarm": (T("清除異常紀錄"), T("清除 Alarm 與 1003h 錯誤歷史？無法復原。")),
            "com": (T("清除通訊異常紀錄"), T("清除 COM_Error 歷史？無法復原。")),
        }.get(kind, (T("清除歷史紀錄"), T("清除 Alarm、COM_Error 與 1003h 錯誤歷史？無法復原。")))
        m = self.app.require_motor()
        if m and self.app.confirm(title, text):
            can_frames = self.app.controller.can_frames

            def clear():
                if kind != "com":
                    m.clear_alarm_history(confirm=True)
                    if can_frames:  # 1003h is a CANopen object; a UART link has no such register
                        m.clear_error_history(confirm=True)
                if kind != "alarm":
                    m.clear_com_error_history(confirm=True)

            self.app.run(clear, lambda _r: self.app.note(T("歷史紀錄已清除"), theme.OK), title)

    def _open_chart(self, _event):
        sel = self.tree.selection()
        if not sel or self.motor is None:
            return
        key = sel[0]
        if key not in self.items:
            return
        if key in self.charts:
            self.charts[key].deiconify()
            self.charts[key].lift()
            return
        name = self.tree.set(key, "name") or key
        self.charts[key] = ChartWindow(self, key, f"Node {self.motor.node}  {key}  {name}")

    # 數據紀錄器 (A_HMI §4.6)
    def toggle_logger(self):
        if self._log_file is not None:
            self._stop_logger()
            return
        path = filedialog.asksaveasfilename(
            title=T("數據紀錄器"), defaultextension=".txt", filetypes=[("DataLogger", "*.txt")]
        )
        if not path:
            return
        self._log_file = open(path, "w", encoding="utf-8")
        names = [f"{key} {i.name}" for key, i in self.items.items() if i.name != "-"]  # A_HMI's title line
        self._log_file.write("\t".join(["Date", "Time", *names]) + "\n")
        self._log_rows = 0
        self.log_btn.configure(text=T("結束"))
        self.log_info.configure(text=T("紀錄中…"))
        self.hold.set(False)

    def _stop_logger(self):
        if self._log_file is not None:
            self._log_file.close()
            self.log_info.configure(text=T("已停止，共 {n} 筆", n=self._log_rows))
        self._log_file = None
        self.log_btn.configure(text=T("開始"))


class ChartWindow(tk.Toplevel):
    """A_HMI §4.5: one item against sample count; 從原點, 暫停／繼續, 存圖, 清除."""

    def __init__(self, page, key, name):
        super().__init__(page)
        self.page, self.key = page, key
        self.title(name)
        self.geometry("680x440")
        self.configure(background=theme.BG)
        self.data: list[float] = []
        self.paused = False
        self.origin = tk.BooleanVar(value=False)
        side = ttk.Frame(self, padding=10)
        side.pack(side="right", fill="y")
        tk.Label(side, text="— data", fg=theme.ACCENT, bg=theme.BG).pack(anchor="w")
        ttk.Checkbutton(side, text=T("從原點"), variable=self.origin, command=self._draw).pack(
            anchor="w", pady=6
        )
        self.pause_btn = ttk.Button(side, text=T("暫停"), command=self._toggle)
        self.pause_btn.pack(fill="x", pady=4)
        self.value = ttk.Label(side, text="", font=(page.app.fonts["mono"], 14))
        self.value.pack(anchor="w", pady=10)
        ttk.Button(side, text=T("清除"), command=self._clear).pack(side="bottom", fill="x", pady=4)
        ttk.Button(side, text=T("存圖"), command=self._save).pack(side="bottom", fill="x", pady=4)
        self.canvas = tk.Canvas(self, background=theme.BG, highlightthickness=0)
        self.canvas.pack(side="left", fill="both", expand=True, padx=(10, 0), pady=10)
        self.canvas.bind("<Configure>", lambda _e: self._draw())
        self.protocol("WM_DELETE_WINDOW", self._close)

    def add(self, value):
        if self.paused:
            return
        self.data.append(value)
        del self.data[:-500]
        self.value.configure(text=f"{value:.6g}" if isinstance(value, float) else str(value))
        self._draw()

    def _toggle(self):
        self.paused = not self.paused
        self.pause_btn.configure(text=T("繼續") if self.paused else T("暫停"))

    def _clear(self):
        self.data = []
        self._draw()

    def _save(self):
        path = filedialog.asksaveasfilename(
            parent=self, title=T("存圖"), defaultextension=".ps", filetypes=[("PostScript", "*.ps")]
        )
        if path:
            self.canvas.postscript(file=path, colormode="color")

    def _close(self):
        self.page.charts.pop(self.key, None)
        self.destroy()

    def _draw(self):
        c = self.canvas
        c.delete("all")
        w, h = max(c.winfo_width(), 100), max(c.winfo_height(), 100)
        left, right, top, bottom = 60, 12, 10, 26
        values = self.data or [0]
        lo, hi = min(values), max(values)
        if self.origin.get():
            lo, hi = min(0, lo), max(0, hi)
        if hi == lo:
            hi, lo = hi + 1, lo - 1
        span = hi - lo
        lo, hi = lo - span * 0.05, hi + span * 0.05
        n = max(len(self.data), 2)
        for i in range(6):
            y = top + (h - top - bottom) * i / 5
            c.create_line(left, y, w - right, y, fill=theme.GRID)
            c.create_text(left - 6, y, anchor="e", text=f"{hi - (hi - lo) * i / 5:.6g}", fill=theme.MUTED)
        for i in range(5):
            x = left + (w - left - right) * i / 4
            c.create_line(x, top, x, h - bottom, fill=theme.GRID)
            c.create_text(x, h - bottom + 13, text=str(int((n - 1) * i / 4)), fill=theme.MUTED)
        c.create_rectangle(left, top, w - right, h - bottom, outline=theme.BORDER)
        if len(self.data) >= 2:
            pts = []
            for i, v in enumerate(self.data):
                pts += [
                    left + (w - left - right) * i / (n - 1),
                    top + (h - top - bottom) * (hi - v) / (hi - lo),
                ]
            c.create_line(*pts, fill=theme.ACCENT, width=2)
