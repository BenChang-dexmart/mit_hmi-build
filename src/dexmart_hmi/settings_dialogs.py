import tkinter as tk
from tkinter import messagebox, ttk

from . import theme
from .i18n import T

PASSWORD = "225"  # as A_HMI (MD.h): it keeps a user out of engineer settings by mistake, it is not a secret
AUTO = "Auto"
_UNSET = object()


def driver_files() -> dict[str, dict[int, tuple[str, str, int]]]:
    """{"OMS2MD1": {100: ("OMS2", "MD1", 100), 101: ...}}: every DRIVERLIST Model+FW with its versions, the
    two lists of A_HMI's 驅動器型號. Empty when the folders cannot be read (the offline view says why)."""
    from dexmart.driverlist import scan_files

    try:
        keys = sorted(scan_files().files)
    except Exception:
        return {}
    out: dict[str, dict[int, tuple[str, str, int]]] = {}
    for model, fw, version in keys:
        out.setdefault(model + fw, {})[version] = (model, fw, version)
    return out


class AdvancedDialog(tk.Toplevel):
    """進階設定, laid out as A_HMI's Settings form: 驅動器型號 (the DRIVERLIST Model+FW and its version, "Auto"
    = the file the firmware names), 存取等級 with its password, and the five 進階工具. Unlike A_HMI, a model
    other than Auto and the tools need access level 3 (the buttons look the same; the click is refused). The
    choice goes to the current axis at once and a new connection starts on Auto, as in A_HMI. A_HMI also
    writes the level to the drive (Modbus 100-123): no known CANopen form, not done."""

    def __init__(self, master, app):
        super().__init__(master)
        self.title(T("進階設定"))
        self.resizable(False, False)
        self.configure(background=theme.BG)
        self.app = app
        self.files = driver_files()
        outer = ttk.Frame(self, padding=14)
        outer.pack()
        left = ttk.Frame(outer)
        left.grid(row=0, column=0, sticky="ns")

        box = ttk.LabelFrame(left, text=T("驅動器型號"), padding=(12, 16))
        box.pack(fill="x")
        self.model_box = ttk.Combobox(box, values=[AUTO, *self.files], state="readonly", width=12)
        self.model_box.pack(side="left")
        self.model_box.bind("<<ComboboxSelected>>", lambda _e: self._model_picked())
        self.version_box = ttk.Combobox(box, state="readonly", width=7)
        self.version_box.pack(side="left", padx=(10, 0))
        self.version_box.bind("<<ComboboxSelected>>", lambda _e: self._version_picked())

        box = ttk.LabelFrame(left, text=T("存取等級"), padding=(12, 16))
        box.pack(fill="both", expand=True, pady=(10, 0))
        ttk.Label(box, text=T("存取等級"), width=10).grid(row=0, column=0, sticky="w", pady=(0, 14))
        self.level_text = ttk.Label(box)
        self.level_text.grid(row=0, column=1, sticky="w", pady=(0, 14))
        ttk.Label(box, text=T("密碼") + ":", width=10).grid(row=1, column=0, sticky="w")
        self.password = tk.StringVar()
        entry = ttk.Entry(box, textvariable=self.password, show="*", width=10)
        entry.grid(row=1, column=1, sticky="w")
        entry.bind("<Return>", lambda _e: self._unlock())
        ttk.Button(box, text="Ok", width=4, command=self._unlock).grid(row=1, column=2, padx=(10, 0))

        tools = ttk.LabelFrame(outer, text=T("進階工具"), padding=10)
        tools.grid(row=0, column=1, sticky="n", padx=(12, 0))
        monitor = app.pages["monitor"]
        ttk.Style(self).configure("Tool.TButton", justify="center")  # two lines, centred as in A_HMI
        self.tools = [
            ttk.Button(tools, text=text, command=command, width=14, style="Tool.TButton")
            for text, command in (
                (T("參數\n回復預設"), self._reset_parameters),
                (T("IO功能\n回復預設"), self._reset_io),
                (T("清除\n異常紀錄"), lambda: monitor.clear_history("alarm")),
                (T("清除\n警告紀錄"), self._clear_warnings),
                (T("清除\n通訊異常紀錄"), lambda: monitor.clear_history("com")),
            )
        ]
        for button in self.tools:
            button.pack(fill="x", pady=4)
        self._show()
        theme.center(self, master)
        theme.modal(self, master)

    # ---------------------------------------------------------------- 驅動器型號
    def _key(self):
        """(model, fw, version) the boxes name, None for Auto."""
        versions = self.files.get(self.model_box.get())
        return versions[int(self.version_box.get()[1:])] if versions else None

    def _show(self, key=_UNSET):
        """Level, and the file in use: the one chosen by hand, else Auto with the version of the current axis."""
        self.level_text.configure(text=str(self.app.access_level))
        m = self.app.motor
        if key is _UNSET:
            key = m.forced_file if m is not None else None
        if key is not None:
            name, versions = key[0] + key[1], sorted(self.files.get(key[0] + key[1], {key[2]: key}))
            version = key[2]
        else:
            driver = m.driver if m is not None else None
            name, version = AUTO, driver.version if driver else 0
            versions = [version]
        self.model_box.set(name)
        self.version_box.configure(values=[f"V{v:04d}" for v in versions])
        self.version_box.set(f"V{version:04d}")
        self._shown = key

    def _model_picked(self):
        name = self.model_box.get()
        if name == AUTO:
            self._use(None)
            return
        versions = self.files[name]
        if self._shown is not None and self._shown[0] + self._shown[1] == name:
            return
        if self._allowed():  # A_HMI's notice, then its first version
            messagebox.showwarning(
                T("驅動器型號"), T("強制使用不同的說明顯示檔有風險\n請謹慎使用"), parent=self
            )
            self._use(versions[min(versions)])
        else:
            self._show()

    def _version_picked(self):
        key = self._key()
        if key is None or key == self._shown:
            return
        if self._allowed():
            self._use(key)
        else:
            self._show()

    def _allowed(self) -> bool:
        return self.app.motor is None or not self._busy(T("驅動器型號"), self.app.motor)

    def _busy(self, title: str, m, gen: int | None = None) -> bool:
        """True, with a box, while a control window or a Net IO run input holds motor m (the change clears
        prepare() and the pages are bound again). gen: also True, silently, after a stop since stop count gen."""
        app = self.app
        if not app.still_free_after_confirm(title, m, app.stop_gen if gen is None else gen):
            return True
        if self.app.mit_group.active():  # driver_file_changed rebinds every page: the group would get FD
            self.app.warn(title, T("MIT 多軸控制執行中，請先停止。"), parent=self)
            return True
        netio = app.netio.page
        if netio._sending or (netio.motion_on() and not app.unrestricted):
            text = T("Net IO 仍開著會讓馬達運轉的輸入：請先在 Net IO 視窗按「全部取消」再執行。")
            messagebox.showwarning(title, text, parent=self)
            return True
        return False

    def _use(self, key):
        app, m = self.app, self.app.motor
        if key == self._shown:
            return
        if m is None:  # not connected: the offline parameter view shows the file
            if key is not None:
                app.pages["params"].show_offline_file(key)
            self._show(key)
            return
        if self._busy(T("驅動器型號"), m):
            self._show()
            return

        def done(_result):
            app.driver_file_changed(m)
            if self.winfo_exists():
                self._show()

        def failed(_exc):
            if self.winfo_exists():
                self._show()

        app.run(lambda: m.use_driver_file(key), done, T("驅動器型號"), on_error=failed)

    # ---------------------------------------------------------------- 存取等級
    def _unlock(self):
        """As A_HMI: the password gives level 3, anything else level 0; the level goes to the drives; then
        it asks whether to close."""
        typed = self.password.get()
        self.password.set("")
        level = 3 if typed == PASSWORD else 0
        if not self.app.set_access_level(level):
            self._show()
            return
        self.app.send_access_level()
        self._show()
        if self.app.ask(T("存取等級"), T("存取等級已設為 {n}，是否關閉進階設定？", n=level), parent=self):
            self.destroy()

    # ---------------------------------------------------------------- 進階工具
    def _tool(self, title: str, text: str, call):
        """One 進階工具 command on the current axis: not while a window controls it, and a confirm. No
        access level, as in A_HMI."""
        app = self.app
        m = app.require_motor()
        gen = app.stop_gen
        if m and not self._busy(title, m) and app.confirm(title, text) and not self._busy(title, m, gen):

            def done(_result):
                app.note(T("{what}：已送出", what=title), theme.OK)
                app.pages["params"].read_all()

            app.run(lambda: call(m), done, title)

    def _reset_parameters(self):
        self._tool(
            T("參數回復預設"),
            T(
                "把驅動器的參數回復成預設值？無法復原。\n這顆馬達自己的校正值與 Node ID 也可能被改回預設：請先用 檔案 → 參數另存為 備份。"
            ),
            lambda m: m.reset_parameters(confirm=True),
        )

    def _reset_io(self):
        self._tool(
            T("IO功能回復預設"),
            T("把驅動器的 IO 功能設定回復成預設值？無法復原。"),
            lambda m: m.reset_io_functions(confirm=True),
        )

    def _clear_warnings(self):
        self._tool(
            T("清除警告紀錄"),
            T("清除警告紀錄？無法復原。"),
            lambda m: m.clear_warning_history(confirm=True),
        )


class TimingDialog(tk.Toplevel):
    """進階 → 連線與更新: SDO timeout and the two refresh intervals (A_HMI's 進階設定 has no such rows)."""

    def __init__(self, master, app):
        super().__init__(master)
        self.title(T("連線與更新"))
        self.resizable(False, False)
        self.configure(background=theme.BG)
        self.app = app
        box = ttk.Frame(self, padding=14)
        box.pack()
        self.sdo = tk.StringVar(value=str(app.settings["sdo_timeout"]))
        params, monitor = app.pages["params"], app.pages["monitor"]
        rows = [
            (T("SDO 逾時（秒，下次連線生效）"), ttk.Entry(box, textvariable=self.sdo, width=8)),
            (
                T("參數頁更新間隔（秒）"),
                ttk.Spinbox(box, from_=1, to=30, textvariable=params.interval, width=6),
            ),
            (
                T("監視資料更新間隔（ms）"),
                ttk.Spinbox(
                    box,
                    from_=theme.MONITOR_MIN_MS,
                    to=5000,
                    increment=10,
                    textvariable=monitor.interval,
                    width=6,
                ),
            ),
        ]
        for r, (label, widget) in enumerate(rows):
            ttk.Label(box, text=label).grid(row=r, column=0, sticky="w", pady=4)
            widget.grid(row=r, column=1, sticky="w", padx=8)
        ttk.Button(box, text="OK", style="Accent.TButton", command=self._ok).grid(
            row=len(rows), column=1, sticky="e", pady=(12, 0)
        )
        theme.center(self, master)
        theme.modal(self, master)

    def _ok(self):
        try:
            self.app.settings["sdo_timeout"] = theme.sdo_timeout(self.sdo.get())
        except ValueError:
            self.app.error(T("連線與更新"), T("SDO 逾時要是 0.05～10 秒"), parent=self)
            return
        try:
            ms = theme.monitor_ms(self.app.pages["monitor"].interval.get())
        except (tk.TclError, ValueError):
            self.app.error(T("連線與更新"), T("監視資料更新間隔要是 20～5000 ms"), parent=self)
            return
        self.app.settings["monitor_ms"] = ms
        self.app.save()
        self.app.pages["monitor"].restart_ticks()
        self.destroy()
