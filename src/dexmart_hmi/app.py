"""Main window, laid out like A_HMI V3.00 (manual UM-01-S0281 §1): menu bar, tabs 參數／監視資料／診斷,
quick toolbar down the right edge, connection status bottom-left. Single motor; MIT control and Net IO open
as separate windows from the 工具 menu and the IO button. 語言 switches the interface live."""

import json
import threading
import tkinter as tk
from tkinter import messagebox, ttk

from dexmart import Controller
from dexmart.models import get_model

from . import theme
from .i18n import LANGS, T, lang, set_lang
from .worker import CMD_DENY, FINE, FRAME_ERROR, LINK_ERROR, READY, REFUSED, TIME_OUT, Worker

APP_VERSION = "Dexmart HMI 0.2"


def status_text(status: str) -> tuple[str, str]:
    """A_HMI §1.4 wording and colours."""
    table = {
        READY: (T("連接埠未開啟"), theme.MUTED),
        FINE: (T("連線正常"), theme.OK),
        TIME_OUT: (T("連線逾時"), theme.DANGER),
        FRAME_ERROR: (T("資料錯誤"), theme.DANGER),
        CMD_DENY: (T("指令拒絕"), theme.DANGER),
        LINK_ERROR: (T("連線中斷"), theme.DANGER),
        REFUSED: (T("拒絕執行"), theme.WARN),
    }
    return table.get(status, (status, theme.DANGER))


def model_names() -> list[str]:
    from importlib.resources import files

    data = json.loads(files("dexmart").joinpath("data/models.json").read_text(encoding="utf-8"))
    return [m["name"] for m in data["models"]]


def parse_nodes(text: str) -> list[int]:
    """'6' or '1-4,6' -> sorted unique node ids in 1..127."""
    nodes: set[int] = set()
    for part in text.replace(" ", "").split(","):
        lo, _, hi = part.partition("-")
        a, b = int(lo), int(hi or lo)  # ValueError on '' or text
        if not 1 <= a <= b <= 127:
            raise ValueError(f"node ids must be 1-127 in ascending ranges: {part!r}")
        nodes.update(range(a, b + 1))
    return sorted(nodes)


def _mock_drives(nodes: list[int]):
    from dexmart import MockDrive

    return [MockDrive(n) for n in nodes]


def _open_controller(s: dict, nodes: list[int], sdo_timeout: float) -> Controller:
    if s["backend"] == "socketcan":
        return Controller.socketcan(s["channel"], sdo_timeout=sdo_timeout)
    if s["backend"] == "mock":
        return Controller.mock(*_mock_drives(nodes), sdo_timeout=sdo_timeout)
    return Controller.pycan(s["backend"], s["channel"], s["bitrate"], sdo_timeout=sdo_timeout)


SCAN_NODES = list(range(1, 16))  # the MIT ids that 09-19 (Max 32) can hold


def scan_nodes(s: dict) -> list[int]:
    """Nodes 1-15 that answer an SDO read of 1001h within 0.1 s. Not while connected (gs_usb opens once)."""
    from dexmart.errors import DexmartError

    controller = _open_controller(s, SCAN_NODES, 0.1)
    found = []
    try:
        for n in SCAN_NODES:
            try:
                controller.add_motor(n, get_model(s["model"])).read_error_register()
                found.append(n)
            except DexmartError:
                pass
    finally:
        controller.close()
    return found


class ConnectDialog(tk.Toplevel):
    """連線設定 (A_HMI §2 Step 2): on CAN the port settings become interface, channel, bitrate and node."""

    def __init__(self, master, settings: dict):
        super().__init__(master)
        self.title(T("連線設定"))
        self.resizable(False, False)
        self.configure(background=theme.BG)
        self.result = None
        self.vars = {k: tk.StringVar(value=str(v)) for k, v in settings.items()}
        outer = ttk.Frame(self, padding=12)
        outer.pack(fill="both", expand=True)
        port = ttk.LabelFrame(outer, text=T("連接埠"), padding=10)
        port.pack(fill="x")
        comm = ttk.LabelFrame(outer, text=T("通訊設定"), padding=10)
        comm.pack(fill="x", pady=(10, 0))
        rows = [
            (
                port,
                T("介面"),
                ttk.Combobox(
                    port,
                    values=["socketcan", "gs_usb", "mock"],
                    state="readonly",
                    textvariable=self.vars["backend"],
                    width=14,
                ),
            ),
            (port, T("通道"), ttk.Entry(port, textvariable=self.vars["channel"], width=16)),
            (
                port,
                T("每秒傳輸位元"),
                ttk.Combobox(
                    port,
                    values=["1000000", "500000", "250000", "125000"],
                    textvariable=self.vars["bitrate"],
                    width=14,
                ),
            ),
            (comm, T("通訊協議"), ttk.Label(comm, text="CANopen + MIT")),
            (comm, "Node IDs", ttk.Entry(comm, textvariable=self.vars["nodes"], width=16)),
            (
                comm,
                T("型號"),
                ttk.Combobox(
                    comm, values=model_names(), state="readonly", textvariable=self.vars["model"], width=14
                ),
            ),
        ]
        counts: dict = {}
        for frame, label, widget in rows:
            r = counts.get(frame, 0)
            counts[frame] = r + 1
            ttk.Label(frame, text=label, width=14).grid(row=r, column=0, sticky="w", pady=3)
            widget.grid(row=r, column=1, sticky="w", pady=3)
        ttk.Label(port, text=T("socketcan：can0　gs_usb：裝置編號 0、1…"), style="Muted.TLabel").grid(
            row=counts[port], column=0, columnspan=2, sticky="w", pady=(4, 0)
        )
        scan = ttk.Button(comm, text=T("掃描 1～15"), command=self._scan)
        scan.grid(row=counts[comm], column=1, sticky="w", pady=(4, 0))
        if master.controller is not None or master._connecting:  # gs_usb opens once
            scan.state(["disabled"])
        ttk.Label(comm, text=T("例：6 或 1-4,6；MIT 只能用 1～15"), style="Muted.TLabel").grid(
            row=counts[comm] + 1, column=0, columnspan=2, sticky="w", pady=(4, 0)
        )
        bar = ttk.Frame(outer)
        bar.pack(fill="x", pady=(12, 0))
        ttk.Button(bar, text=T("取消"), command=self.destroy).pack(side="right")
        ttk.Button(bar, text="OK", style="Accent.TButton", command=self._ok).pack(side="right", padx=6)
        self.bind("<Return>", lambda _e: self._ok())
        self.bind("<Escape>", lambda _e: self.destroy())
        theme.center(self, master)
        theme.modal(self, master)

    def _ok(self):
        try:
            self.result = {
                "backend": self.vars["backend"].get(),
                "channel": self.vars["channel"].get().strip(),
                "bitrate": int(self.vars["bitrate"].get()),
                "nodes": ",".join(map(str, parse_nodes(self.vars["nodes"].get()))),
                "model": self.vars["model"].get(),
                "sdo_timeout": float(self.vars["sdo_timeout"].get()),
            }
        except ValueError as exc:
            messagebox.showerror(T("連線設定"), T("數值錯誤：{e}", e=exc), parent=self)
            return
        self.destroy()

    def _scan(self):
        s = {k: v.get() for k, v in self.vars.items()}
        s["bitrate"] = int(s["bitrate"])
        self.configure(cursor="watch")
        self.update_idletasks()
        try:  # ponytail: blocks the dialog for up to 1.5 s; move to the worker if that ever matters
            found = scan_nodes(s)
        except Exception as exc:
            messagebox.showerror(T("掃描 1～15"), f"{type(exc).__name__}: {exc}", parent=self)
            return
        finally:
            self.configure(cursor="")
        if found:
            self.vars["nodes"].set(",".join(map(str, found)))
        messagebox.showinfo(
            T("掃描 1～15"), T("找到：{n}", n=", ".join(map(str, found)) or T("無")), parent=self
        )


class AdvancedDialog(tk.Toplevel):
    """進階設定: SDO timeout and refresh intervals (A_HMI's own advanced page is not documented)."""

    def __init__(self, master, app):
        super().__init__(master)
        self.title(T("進階設定"))
        self.resizable(False, False)
        self.configure(background=theme.BG)
        self.app = app
        frame = ttk.Frame(self, padding=14)
        frame.pack()
        self.sdo = tk.StringVar(value=str(app.settings["sdo_timeout"]))
        params, monitor = app.pages["params"], app.pages["monitor"]
        rows = [
            (T("SDO 逾時（秒，下次連線生效）"), ttk.Entry(frame, textvariable=self.sdo, width=8)),
            (
                T("參數頁更新間隔（秒）"),
                ttk.Spinbox(frame, from_=1, to=30, textvariable=params.interval, width=6),
            ),
            (
                T("監視資料更新間隔（ms）"),
                ttk.Spinbox(frame, from_=100, to=5000, increment=100, textvariable=monitor.interval, width=6),
            ),
        ]
        for r, (label, widget) in enumerate(rows):
            ttk.Label(frame, text=label).grid(row=r, column=0, sticky="w", pady=4)
            widget.grid(row=r, column=1, sticky="w", padx=8)
        ttk.Button(frame, text="OK", style="Accent.TButton", command=self._ok).grid(
            row=len(rows), column=1, sticky="e", pady=(12, 0)
        )
        theme.center(self, master)
        theme.modal(self, master)

    def _ok(self):
        try:
            self.app.settings["sdo_timeout"] = float(self.sdo.get())
        except ValueError:
            messagebox.showerror(T("進階設定"), T("SDO 逾時要是數字"), parent=self)
            return
        self.app.save()
        self.destroy()


class App(tk.Tk):
    def __init__(self, settings: dict):
        super().__init__()
        self.settings = dict(settings)  # __main__ merged the saved connection under the command line
        set_lang(theme.load_settings().get("lang", "zh_TW"))
        self.title("Dexmart HMI")
        self.geometry("1100x700")
        self.minsize(820, 520)
        self.controller: Controller | None = None
        self.motor = None
        self.online: set[int] = set()
        self.overview = None
        self.axis_windows: dict = {}
        self.stop_gen = (
            0  # bumped by every stop: a confirmed Enable that has not run yet must not run after it
        )
        self._connecting = False
        self.worker = Worker(self, self._set_status)
        self.body = None
        self._build_menu()
        self._build()
        self.bind_all("<Escape>", lambda _e: self.emergency_stop(), add="+")
        self.protocol("WM_DELETE_WINDOW", self._quit)

    def save(self):
        theme.save_settings({"lang": lang(), "connection": self.settings})

    # ------------------------------------------------------------------ layout
    def _build(self):
        self.fonts = theme.apply(self, lang())
        self.body = ttk.Frame(self)
        self.body.pack(fill="both", expand=True)
        status = ttk.Frame(self.body, style="Status.TFrame", padding=(8, 3))
        status.pack(side="bottom", fill="x")
        self.status_dot = tk.Label(status, text="●", bg=theme.PANEL, font=("TkDefaultFont", 11))
        self.status_dot.pack(side="left")
        self.status_label = tk.Label(status, text="", anchor="w", bg=theme.PANEL)
        self.status_label.pack(side="left", padx=(4, 0))
        self.conn_text = ttk.Label(status, text="", style="Status.TLabel")
        self.conn_text.pack(side="right")

        tools = tk.Frame(self.body, bg=theme.PANEL, highlightthickness=1, highlightbackground=theme.BORDER)
        tools.pack(side="right", fill="y")

        def tool(text, cmd, fg, bg=theme.BG, tip=""):
            b = tk.Button(
                tools,
                text=text,
                command=cmd,
                fg=fg,
                bg=bg,
                activebackground=bg,
                activeforeground=fg,
                width=2,
                height=1,
                font=("TkHeadingFont", 13),
                relief="flat",
                bd=0,
                highlightthickness=1,
                highlightbackground=theme.BORDER,
                cursor="hand2",
            )
            b.tip = tip
            return b

        self.btn_connect = tool("✔", self.connect, theme.OK, tip=T("連線"))
        self.btn_disconnect = tool("✖", self.disconnect, theme.DANGER, tip=T("中斷連線"))
        top = [
            self.btn_connect,
            self.btn_disconnect,
            tool("IO", self.open_netio, "#ffffff", theme.ACCENT, T("Net IO")),
            tool("▦", self.open_overview, theme.ACCENT, tip=T("多軸總覽")),
            tool("⚙", self.edit_settings, theme.ACCENT, tip=T("連線設定")),
        ]
        for b in top:
            b.pack(side="top", pady=(6, 0), padx=6, ipadx=4, ipady=4)
        bottom = [
            tool("■", self.emergency_stop, "#ffffff", "#8c0000", T("緊急停止 (Esc)：對全部馬達送 FD")),
            tool("C", self.configure_drive, "#ffffff", theme.ACCENT, "Configure"),
            tool("R", self.alarm_reset, "#ffffff", theme.DANGER, "Alarm Reset"),
        ]
        for b in bottom:
            b.pack(side="bottom", pady=(0, 6), padx=6, ipadx=4, ipady=4)
        self._tip = tk.Label(self.body, bg="#ffffe0", relief="solid", bd=1, padx=6, pady=2)
        for b in top + bottom:
            b.bind("<Enter>", lambda _e, w=b: self._show_tip(w))
            b.bind("<Leave>", lambda _e: self._tip.place_forget())

        axis = ttk.Frame(self.body, padding=(6, 4, 0, 0))
        axis.pack(side="top", fill="x")
        ttk.Label(axis, text=T("目前軸")).pack(side="left")
        self.axis_box = ttk.Combobox(axis, state="readonly", width=28)
        self.axis_box.pack(side="left", padx=(6, 0))
        self.axis_box.bind("<<ComboboxSelected>>", lambda _e: self._axis_picked())
        self._axis_nodes: list[int] = []

        self.notebook = ttk.Notebook(self.body)
        self.notebook.pack(side="left", fill="both", expand=True, padx=(6, 4), pady=(4, 2))

        from .pages import DiagnosisPage, MitWindow, MonitorPage, NetIoWindow, ParamsPage

        self.pages = {}
        for key, title, cls in (
            ("params", T("參數"), ParamsPage),
            ("monitor", T("監視資料"), MonitorPage),
            ("diag", T("診斷"), DiagnosisPage),
        ):
            page = cls(self.notebook, self)
            self.notebook.add(page, text=title)
            self.pages[key] = page
        self.mit = MitWindow(self)  # tool windows exist all the time, hidden until opened
        self.netio = NetIoWindow(self)
        self._listeners = [*self.pages.values(), self.mit, self.netio]
        self._update_buttons()
        self._set_status(FINE if self.controller else READY, None)
        self._refresh_axis_box()

    def _build_menu(self):
        """Build the menubar once; a language change only relabels it (replacing a menubar takes seconds on X11)."""
        self._menu_labels = []  # (menu, index, source text)
        menu = tk.Menu(self, tearoff=False)

        def cascade(title, items):
            sub = tk.Menu(menu, tearoff=False)
            for item in items:
                if item is None:
                    sub.add_separator()
                    continue
                text, cmd = item
                sub.add_command(label=T(text), command=cmd)
                self._menu_labels.append((sub, sub.index("end"), text))
            menu.add_cascade(label=T(title), menu=sub)
            self._menu_labels.append((menu, menu.index("end"), title))
            return sub

        cascade(
            "檔案",
            [
                ("開啟檔案", lambda: self.pages["params"].open_file()),
                ("參數另存為", lambda: self.pages["params"].save_file()),
                None,
                ("離開", self._quit),
            ],
        )
        cascade("檢視", [("驅動器資料", self.show_info), ("多軸總覽", self.open_overview)])
        cascade(
            "工具",
            [
                ("MIT 控制", self.open_mit),
                ("Net IO", self.open_netio),
                None,
                ("清除歷史紀錄", lambda: self.pages["monitor"].clear_history()),
                ("Reset Drive（NMT Reset Node）", self.reset_node),
            ],
        )
        cascade("進階", [("進階設定", lambda: AdvancedDialog(self, self))])
        lang_menu = tk.Menu(menu, tearoff=False)
        self.lang_var = tk.StringVar(value=lang())
        for code, label in LANGS.items():
            lang_menu.add_radiobutton(
                label=label, variable=self.lang_var, value=code, command=lambda c=code: self.set_language(c)
            )
        menu.add_cascade(label=T("語言") + " (Language)", menu=lang_menu)
        self._lang_index = menu.index("end")
        cascade("幫助", [("人機版本資訊", self.show_about)])
        self.configure(menu=menu)

    def _label_menu(self):
        for sub, index, text in self._menu_labels:
            sub.entryconfigure(index, label=T(text))
        self.nametowidget(self["menu"]).entryconfigure(self._lang_index, label=T("語言") + " (Language)")

    def set_language(self, code: str):
        """Rebuild every window in the new language; the connection and the drive state are kept."""
        if code == lang():
            return
        if self.mit.active():
            messagebox.showwarning(T("語言"), T("MIT 控制執行中，請先停止再切換語言。"))
            self.lang_var.set(lang())
            return
        set_lang(code)
        self.save()
        # rebuild after the menu callback returns: replacing the menubar from its own command loses it on X11
        self.after_idle(self._rebuild)

    def _rebuild(self):
        self._close_axis_windows()  # reopened in the new language on demand
        for page in self._listeners:
            page.on_disconnected()
        for win in (self.mit, self.netio, self.body):
            win.destroy()  # before the fonts change, so the old widgets are not laid out again
        self._label_menu()
        self._build()
        if self.motor is not None:
            self._show_connection()
            for page in self._listeners:
                page.on_connected(self.motor)

    def _show_tip(self, widget):
        self._tip.configure(text=widget.tip)
        x = widget.winfo_rootx() - self.body.winfo_rootx() - self._tip.winfo_reqwidth() - 6
        y = widget.winfo_rooty() - self.body.winfo_rooty() + 4
        self._tip.place(x=max(0, x), y=y)

    def _update_buttons(self):
        connected = self.controller is not None
        self.btn_connect.configure(state="disabled" if connected or self._connecting else "normal")
        self.btn_disconnect.configure(state="normal" if connected else "disabled")

    def _set_status(self, status: str, exc):
        if self.body is None:
            return
        text, colour = status_text(status)
        if self.controller is None and status in (FINE, READY):
            text, colour = status_text(READY)
        self.status_dot.configure(fg=colour)
        self.status_label.configure(text=text if exc is None else f"{text}：{exc}", fg=colour)

    def note(self, text: str, colour: str = theme.WARN):
        self.status_label.configure(text=text, fg=colour)

    # ------------------------------------------------------------------ helpers for pages
    def require_motor(self):
        if self.motor is None:
            messagebox.showwarning(T("未連線"), T("請先連線"))
            return None
        return self.motor

    def run(self, fn, done=None, what: str = ""):
        """Run fn() on the worker; errors pop up with `what` as title (status bar only while MIT runs)."""

        def error(exc):
            if self.mit.active():  # no modal box while MIT runs: it would hide the stop button
                self._set_status(T("{what} 失敗", what=what or T("錯誤")), exc)
                return
            messagebox.showerror(what or T("錯誤"), f"{type(exc).__name__}: {exc}")

        self.worker.submit(fn, done, error)

    def confirm(self, title: str, text: str) -> bool:
        return messagebox.askyesno(title, text, icon="warning")

    # ------------------------------------------------------------------ connection
    def edit_settings(self):
        dialog = ConnectDialog(self, self.settings)
        self.wait_window(dialog)
        if dialog.result:
            self.settings.update(dialog.result)
            self.save()

    def connect(self):
        if self.controller is not None or self._connecting:
            return
        self._connecting = True
        self._update_buttons()
        self.note(T("連線中…"), theme.MUTED)
        s = dict(self.settings)

        def open_bus():
            from dexmart.errors import DexmartError, SdoTimeoutError

            nodes = parse_nodes(s["nodes"])
            controller = _open_controller(s, nodes, s["sdo_timeout"])
            try:
                online = []
                for n in nodes:
                    motor = controller.add_motor(n, get_model(s["model"]))
                    try:
                        motor.identity  # first SDO exchange: proves the node answers
                        online.append(n)
                    except DexmartError:
                        pass  # offline: kept, the overview retries it
                if not online:
                    raise SdoTimeoutError(f"no node answered: {', '.join(map(str, nodes))}")
            except BaseException:
                controller.close()
                raise
            current = s.get("current") if s.get("current") in online else online[0]
            return controller, online, current

        def done(result):
            self._connecting = False
            if isinstance(result, BaseException):
                self._update_buttons()
                self._set_status(READY, None)
                messagebox.showerror(T("連線"), f"{type(result).__name__}: {result}")
                return
            self.controller, online, current = result
            self.online = set(online)
            self.motor = self.controller.motors[current]
            self.settings["current"] = current
            self.connected_with = s
            self._update_buttons()
            self._refresh_axis_box()
            self._show_connection()
            self._set_status(FINE, None)
            for page in self._listeners:
                page.on_connected(self.motor)

        self.worker.submit(open_bus, done, done)

    def _show_connection(self):
        s, ident = self.connected_with, self.motor.identity
        verified = ident.firmware_version in self.motor.model.verified_firmware
        self.conn_text.configure(
            text=f"{s['backend']}:{s['channel']}   Node {self.motor.node}   {ident.device_name}   {ident.firmware_version}"
            + ("" if verified else "   " + T("（韌體未驗證：唯讀）"))
        )

    def _refresh_axis_box(self):
        motors = self.controller.motors if self.controller else {}
        self._axis_nodes = sorted(motors)
        self.axis_box.configure(
            values=[
                f"Node {n}  {motors[n].model.name}" + ("" if n in self.online else "  " + T("（離線）"))
                for n in self._axis_nodes
            ]
        )
        if self.motor is not None:
            self.axis_box.current(self._axis_nodes.index(self.motor.node))
        else:
            self.axis_box.set("")

    def _axis_picked(self):
        self.select_axis(self._axis_nodes[self.axis_box.current()])
        self._refresh_axis_box()  # a refused switch shows the current axis again

    def select_axis(self, node: int):
        """Point every page and tool window at another connected motor."""
        if self.controller is None or self.motor is None or node == self.motor.node:
            return
        if node not in self.online:
            messagebox.showwarning(T("目前軸"), T("Node {n} 離線，不能切換。", n=node))
            return
        if self.mit.active():
            messagebox.showwarning(T("目前軸"), T("MIT 控制執行中，請先停止再切換軸。"))
            return
        for page in self._listeners:
            page.on_disconnected()
        self.motor = self.controller.motors[node]
        self.settings["current"] = node
        self.save()
        self._show_connection()
        for page in self._listeners:
            page.on_connected(self.motor)

    def disconnect(self):
        if self.controller is None:
            return
        self.emergency_stop()
        self._close_axis_windows()
        for page in self._listeners:
            page.on_disconnected()
        controller, self.controller, self.motor = self.controller, None, None
        self.online = set()
        self._update_buttons()
        self._refresh_axis_box()
        self.conn_text.configure(text="")
        self.run(controller.close, lambda _r: self._set_status(READY, None), T("中斷連線"))

    # ------------------------------------------------------------------ menu / toolbar actions
    def open_mit(self):
        self.mit.show()

    def open_netio(self):
        self.netio.show()

    def open_overview(self):
        from .pages import OverviewWindow

        if self.overview is not None:
            self.overview.deiconify()
            self.overview.lift()
            return
        self.overview = OverviewWindow(self)

    def open_axis_monitor(self, node: int):
        from .pages import AxisMonitorWindow

        if self.controller is None or node not in self.controller.motors:
            return
        if node not in self.online:
            messagebox.showwarning(T("多軸總覽"), T("Node {n} 離線，不能切換。", n=node))
            return
        window = self.axis_windows.get(node)
        if window is not None:
            window.deiconify()
            window.lift()
            return
        self.axis_windows[node] = AxisMonitorWindow(self, self.controller.motors[node])

    def mark_online(self, node: int):
        self.online.add(node)
        self._refresh_axis_box()
        if node in self.axis_windows:
            self.axis_windows[node].show_online(True)

    def mark_offline(self, node: int):
        self.online.discard(node)
        self._refresh_axis_box()
        if node in self.axis_windows:
            self.axis_windows[node].show_online(False)

    def _close_axis_windows(self):
        for window in list(self.axis_windows.values()):
            window.close()
        if self.overview is not None:
            self.overview.close()

    def show_about(self):
        messagebox.showinfo(
            T("人機版本資訊"),
            T(
                "{v}\n介面依 A_HMI V3.00（UM-01-S0281）\n參數說明檔只有繁體中文版："
                "參數、監視與診斷的名稱和說明以繁體中文顯示。",
                v=APP_VERSION,
            ),
        )

    def show_info(self):
        m = self.require_motor()
        if m is None:
            return

        def read():
            ident = m.identity
            driver = m.driver
            return "\n".join(
                [
                    f"Device name (1008h): {ident.device_name}",
                    f"Hardware (1009h): {ident.hardware_version}",
                    f"Firmware (100Ah): {ident.firmware_version}",
                    T(
                        "參數說明檔：{f}",
                        f=f"{driver.model}{driver.fw}_V{driver.version:04d}"
                        if driver
                        else T("無（只能原始讀寫）"),
                    ),
                    T("型號：{m}（峰值力矩 {t} Nm）", m=m.model.name, t=m.model.peak_torque_nm),
                    T(
                        "韌體已驗證：{v}",
                        v=T("是") if ident.firmware_version in m.model.verified_firmware else T("否（唯讀）"),
                    ),
                    f"Error register (1001h): {m.read_error_register():#04x}",
                    f"Heartbeat (1017h): {m.read_heartbeat_time()} ms",
                ]
            )

        self.run(read, lambda text: messagebox.showinfo(T("驅動器資料"), text), T("驅動器資料"))

    def alarm_reset(self):
        m = self.require_motor()
        if m and self.confirm(
            "Alarm Reset",
            T(
                "送出 Alarm Reset？\n解除後驅動器是否恢復運轉：UNKNOWN。\n"
                "通訊逾時（alarm 21）無法用此解除，需 Reset Drive。"
            ),
        ):
            self.run(lambda: m.alarm_reset(confirm=True), None, "Alarm Reset")

    def configure_drive(self):
        m = self.require_motor()
        if m and self.confirm(
            "Configure", T("送出 Configure？\nRAM 中生效方式為 C 的參數會生效（不會寫入 EEP）。")
        ):
            self.run(
                lambda: m.configure(confirm=True),
                lambda _r: self.note(T("Configure 已送出"), theme.OK),
                "Configure",
            )

    def reset_node(self):
        m = self.require_motor()
        if m and self.confirm(
            "Reset Drive", T("NMT Reset Node：驅動器重新開機並放掉出力，RAM 回到 EEP 的值。繼續？")
        ):
            controller = self.controller
            self.mit.stop_stream()
            self.run(lambda: controller.nmt_reset_node(m.node, confirm=True), None, "Reset Drive")

    def emergency_stop(self):
        """FD to every motor right now on the Tk thread (disable() is lock-free), then the registered
        Multi-Drive / CiA 402 stops on a side thread so a slow SDO never delays an FD."""
        self.stop_gen += 1
        self.worker.clear()  # dropped jobs never call back: reset the pending flags that wait for them
        windows = [self.overview, *(w.page for w in self.axis_windows.values())]
        for page in [w for w in windows if w is not None] + [self.pages["monitor"]]:
            page._pending = False
        controller = self.controller
        self.mit._enabling = False
        # FD first, to every motor: nothing below may delay or skip it
        fd_errors = controller.disable_all(stops=False) if controller is not None else {}
        try:
            self.mit.stop_stream()  # frames after the FD meet a disabled drive
        except Exception:
            pass
        if controller is None:
            return
        if fd_errors:
            detail = "; ".join(f"Node {n}: {', '.join(e)}" for n, e in sorted(fd_errors.items()))
            messagebox.showerror(T("緊急停止"), T("FD 送出失敗：{e}\n請直接切斷電源。", e=detail))
        motors = list(controller.motors.values())
        threading.Thread(target=lambda: controller.run_stops(motors), name="hmi-estop", daemon=True).start()
        self.note(T("已送出停止（FD）"), theme.DANGER)

    def _quit(self):
        self.save()
        if self.controller is not None:
            self.emergency_stop()
            controller = self.controller
            self.controller = None
            try:
                controller.close()
            except Exception:
                pass
        self.destroy()
