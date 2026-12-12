import time
import tkinter as tk
from datetime import date, datetime, timedelta
from pathlib import Path
from tkinter import ttk
from typing import Any

from . import log, theme
from .daterange import LOG_NAME, MonthCalendar, RangePick, logged_days
from .i18n import T


class LogWindow(tk.Toplevel):
    """幫助 → 檢視日誌: the newest log file, last LINES lines, newest at the bottom; 重新整理 reads it again,
    開啟資料夾 opens the log folder in the file manager."""

    LINES = 2000

    def __init__(self, master, directory: Path | None = None):
        super().__init__(master)
        self.directory = directory or log.log_dir()
        self.title(T("檢視日誌"))
        self.geometry("900x500")
        outer = ttk.Frame(self, padding=10)
        outer.pack(fill="both", expand=True)
        buttons = ttk.Frame(outer)
        buttons.pack(side="bottom", fill="x", pady=(8, 0))
        ttk.Button(buttons, text=T("關閉"), command=self.destroy).pack(side="right")
        ttk.Button(buttons, text=T("開啟資料夾"), command=self.open_folder).pack(side="right", padx=6)
        ttk.Button(buttons, text=T("重新整理"), command=self.refresh).pack(side="right")
        ttk.Button(buttons, text=T("匯出日誌…"), command=self._open_export).pack(side="right", padx=6)
        self.name = ttk.Label(buttons, style="Muted.TLabel")
        self.name.pack(side="left")
        ys, xs = ttk.Scrollbar(outer, orient="vertical"), ttk.Scrollbar(outer, orient="horizontal")
        self.text = tk.Text(
            outer, wrap="none", font="TkFixedFont", yscrollcommand=ys.set, xscrollcommand=xs.set
        )
        ys.configure(command=self.text.yview)
        xs.configure(command=self.text.xview)
        ys.pack(side="right", fill="y")
        xs.pack(side="bottom", fill="x")
        self.text.pack(side="left", fill="both", expand=True)
        self.refresh()

    def newest(self) -> Path | None:
        files = sorted(self.directory.glob("hmi-*.log"))
        return files[-1] if files else None

    def refresh(self):
        file = self.newest()
        if file is None:
            lines, name = [T("沒有日誌")], ""
        else:
            lines = file.read_text(encoding="utf-8", errors="replace").splitlines()[-self.LINES :]
            name = str(file)
        self.name.configure(text=name)
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.insert("1.0", "\n".join(lines))
        self.text.configure(state="disabled")
        self.text.see("end")

    def _open_export(self) -> None:
        """Guard: refuse while MIT streams (a modal dialog would hide the stop button)."""
        app: Any = self.master
        if app.mit_active():
            app.warn(T("匯出日誌…"), T("MIT 控制執行中，請先停止。"))
            return
        LogExportDialog(self, self.directory)

    def open_folder(self):
        import webbrowser

        self.directory.mkdir(parents=True, exist_ok=True)
        webbrowser.open(self.directory.as_uri())


class LogExportDialog(tk.Toplevel):
    """匯出日誌…: export lines from the current session or from a day range clicked on a month calendar."""

    def __init__(self, master, directory: Path):
        super().__init__(master)
        self.directory = directory
        self.title(T("匯出日誌…"))
        self.resizable(False, False)
        outer = ttk.Frame(self, padding=12)
        outer.pack(fill="both", expand=True)

        self.mode = tk.StringVar(value="session")
        session_ok = log.session_start is not None and log.path is not None

        rb_session = ttk.Radiobutton(
            outer, text=T("本次連線"), variable=self.mode, value="session", command=self._mode_changed
        )
        rb_session.grid(row=0, column=0, sticky="w", pady=3)
        if not session_ok:
            rb_session.state(["disabled"])
            self.mode.set("range")

        rb_range = ttk.Radiobutton(
            outer, text=T("日期範圍"), variable=self.mode, value="range", command=self._mode_changed
        )
        rb_range.grid(row=1, column=0, sticky="w", pady=3)

        btn_frame = ttk.Frame(outer)
        for label, days in [(T("近 3 天"), 3), (T("近 7 天"), 7), (T("近 30 天"), 30)]:
            ttk.Button(btn_frame, text=label, command=lambda d=days: self._fill_preset(d)).pack(
                side="left", padx=(0, 4)
            )
        btn_frame.grid(row=2, column=0, sticky="w", pady=(4, 2))

        today = date.today()
        self.pick = RangePick(today - timedelta(days=6), today)
        self.range_text = ttk.Label(outer)
        self.calendar = MonthCalendar(outer, self.pick, logged_days(directory), self._range_changed)
        self.calendar.grid(row=3, column=0, pady=(6, 2))
        self.range_text.grid(row=4, column=0, pady=2)
        self._range_changed()

        self._range_widgets = [btn_frame, self.calendar, self.range_text]

        bar = ttk.Frame(outer)
        bar.grid(row=5, column=0, sticky="e", pady=(12, 0))
        ttk.Button(bar, text=T("取消"), command=self.destroy).pack(side="right")
        ttk.Button(bar, text=T("匯出"), style="Accent.TButton", command=self._export).pack(
            side="right", padx=6
        )

        self._mode_changed()
        theme.center(self, master)
        theme.modal(self, master)

    def _range_changed(self) -> None:
        self.range_text.configure(text=self.pick.text())

    def _fill_preset(self, days: int) -> None:
        today = date.today()
        self.pick.set(today - timedelta(days=days - 1), today)
        self.calendar.show_month(today)
        self._range_changed()

    def _mode_changed(self) -> None:
        in_range = self.mode.get() == "range"
        for w in self._range_widgets:
            w.grid() if in_range else w.grid_remove()

    def _export(self) -> None:
        from tkinter import filedialog

        dest = filedialog.asksaveasfilename(
            parent=self,
            defaultextension=".log",
            filetypes=[("log", "*.log")],
            initialfile=time.strftime("dexmart-hmi-log-%Y%m%d.log"),
        )
        if not dest:
            return

        app = self.nametowidget(".")
        dest_path = Path(dest).resolve()
        if dest_path.parent == self.directory.resolve() and LOG_NAME.match(dest_path.name):
            app.error(T("匯出日誌…"), T("不能覆寫來源日誌檔案"), parent=self)
            return

        try:
            lines = self._collect_lines()
        except (OSError, ValueError) as exc:
            app.error(T("匯出日誌…"), str(exc), parent=self)
            return

        if not lines:
            app.info(T("匯出日誌…"), T("沒有連線記錄可匯出"), parent=self)
            return

        try:
            Path(dest).write_text("\n".join(lines) + "\n", encoding="utf-8")
        except OSError as exc:
            app.error(T("匯出日誌…"), str(exc), parent=self)
            return

        app.info(T("匯出日誌…"), T("已存到 {p}", p=dest), parent=self)
        self.destroy()

    def _collect_lines(self) -> list[str]:
        if self.mode.get() == "session":
            return self._session_lines()
        return self._range_lines(self.pick.start, self.pick.end)

    def _session_lines(self) -> list[str]:
        if log.session_start is None or log.path is None:
            return []
        cutoff = datetime.fromtimestamp(log.session_start)
        raw = log.path.read_text(encoding="utf-8", errors="replace").splitlines()
        result: list[str] = []
        include = False
        for line in raw:
            ts_str = line[:23]
            try:
                ts = datetime.strptime(ts_str, "%Y-%m-%d %H:%M:%S,%f")
                include = ts >= cutoff
            except ValueError:
                pass  # continuation line: keep the current include state
            if include:
                result.append(line)
        return result

    def _range_lines(self, from_date, to_date) -> list[str]:
        from_name = from_date.strftime("hmi-%Y%m%d.log")
        to_name = to_date.strftime("hmi-%Y%m%d.log")
        files = sorted(
            f for f in self.directory.iterdir() if LOG_NAME.match(f.name) and from_name <= f.name <= to_name
        )
        result: list[str] = []
        for f in files:
            result.extend(f.read_text(encoding="utf-8", errors="replace").splitlines())
        return result
