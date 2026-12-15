"""Pages laid out like A_HMI V3.00: 參數 (§3), 監視資料 (§4), 診斷 (§5), plus the MIT and Net IO tool windows."""

import csv
import os
import sys
import threading
import time
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import filedialog as filedialog
from tkinter import messagebox, ttk

from dexmart.cia402 import (
    BASIC_JOINT,
    HOMING,
    MODES,
    PROFILE_POSITION,
    PROFILE_TORQUE,
    PROFILE_VELOCITY,
    decode_state,
    homing_status,
)
from dexmart.errors import (
    SafetyError,
    SdoAbortError,
    SdoProtocolError,
    SessionClosedError,
)

from . import log, stop_reports, theme
from .calc_dialog import CalcDialog as CalcDialog
from .diagnosis_page import DiagnosisPage
from .drive_info import DriveInfoWindow as DriveInfoWindow
from .drive_info import NoteWindow, _sentences
from .drive_info import hweep_section as hweep_section
from .drive_info import read_hweep as read_hweep
from .fields import int_in
from .fields import snap_value as snap_value
from .i18n import T
from .minimaster import RunKind
from .mit_page import MitPage
from .monitor_page import ChartWindow as ChartWindow
from .monitor_page import MonitorPage
from .net_io_page import NetIoPage
from .page_base import Page as Page
from .page_base import ToolPage
from .page_base import apply_notice as apply_notice
from .page_base import offline_files as offline_files
from .params_page import FileWindow as FileWindow
from .params_page import ParamsPage as ParamsPage
from .worker import JobCancelled, describe

# --------------------------------------------------------------------------- CiA 402 (§17 over SDO)
# ESTIMATE constants: the output angle is UNVERIFIED until the drive's own units are measured (see docs/CIA402_PAGE.md)
INC_PER_MOTOR_REV = 20000  # 608Fh = 20000/1 on PJI106 (bench 2026-10-15); motor or output rev: UNKNOWN
GEAR_RATIO = 9  # MIT gear ratio 01-29/30 = 9/1
WINDOW_DEFAULT, WINDOW_MAX = 500, 50000  # inc: safety window half-width
VMAX_DEFAULT, VMAX_MAX = 1000, 10000  # inc/s
# inc/s^2. 2000 left the PV speed demand (606Bh) at 0 on PJI106 and PJI78 (bench 2026-11-11); 200000 ran PP on
# PJI78 (2026-10-19) and the PJI106 default is 500000. Why 2000 does not ramp: UNKNOWN.
ACC_DEFAULT, ACC_MAX = 200000, 1000000
POS_MIN, POS_MAX = -(1 << 31), (1 << 31) - 1  # 6064h and 607Ah are signed 32-bit
# 6071h in Basic Joint Control: 0.1 % of the rated torque (PJI106: 100 = 1 Nm); the SDK also caps it at 6072h
TORQUE_DEFAULT, TORQUE_MAX = 100, 1000
# PT panel (Basic Joint Control, Kp = Ks = 0: no damping in the drive, a free PJI106 gains about
# 1.1e6 inc/s^2 at 150; bench 2026-11-12). The window limits the speed itself: the torque fades to 0 over the
# top TQ_FADE of the limit, and above TQ_TRIP x the limit the run ends in a quick stop. A set-point stays until
# 歸零 or a stop (user 2026-11-12: the 3 s auto zero of 2026-11-11 was for testing), so this guard runs on its
# own thread for as long as the torque is on.
TQ_VMAX_DEFAULT, TQ_VMAX_MAX = 100000, 300000  # inc/s (100000 = 5 motor rev/s)
# homing guard of the window (bench 2026-11-17: a method 1 run went 191800 inc before its switch came)
HM_TIMEOUT_DEFAULT, HM_TIMEOUT_MAX = 120, 3600  # s (33/34 at vmax 1000 need up to 80 s)
HM_TRAVEL_DEFAULT, HM_TRAVEL_MAX = 200000, 10000000  # inc (PJI106: 180000 = one output turn)
TQ_FADE, TQ_TRIP = 0.5, 1.5
TQ_PERIOD = 0.005  # s between speed samples (6064h differences; 606Ch lags about 0.1 s)
PT_SLOPE = 1000  # per mille per s: the PT panel ramps 6071h itself (the drive's 6087h reads 1000)

# CiA 402 window mode list: (key, 6060h value, title, notes, hint). The window shows the one-line hint; the notes
# are in the 說明 box (user 2026-11-12: too much text; user 2026-12-07: no bench records in the window). PT goes
# out as Basic Joint Control: mode 4 gives no torque on the PJI106. Every mode is
# open (user decision 2026-11-11, #5). Bench: PJI106 node 3, 2026-11-11 (docs/ACCEPTANCE.md, step 23).
CIA402_MODES = (
    (
        "pp",
        PROFILE_POSITION,
        "PP 位置（Profile Position）",
        "馬達走到絕對位置後亮「目標到達」。加減速設得太小時馬達可能不動。",
        "輸入絕對位置，按 Move。目標必須在安全窗口內。",
    ),
    (
        "pv",
        PROFILE_VELOCITY,
        "PV 速度（Profile Velocity）",
        "馬達以設定速度持續轉動。加減速設得太小時馬達可能不轉。",
        "輸入速度，按「送出」。按「歸零」或任一紅色停止鍵才會停。",
    ),
    (
        "pt",
        BASIC_JOINT,
        "PT 力矩（斜坡）",
        "力矩以 Basic Joint Control（6060h = −1）送出，單位 ‰ 是額定力矩的千分之一，以斜坡加上去；速度接近「力矩模式速度上限」時自動減小。空載時馬達會加速，最高到速度上限；歸零後滑行停下。",
        "按「送出」後力矩以斜坡加上並維持；「歸零」只放掉力矩，不煞車。100‰ = 額定力矩的 10%。",
    ),
    (
        "hm",
        HOMING,
        "Homing 原點復歸",
        "method 37 把目前位置設為 0，馬達不轉。method 33／34 只找編碼器 Z 相（33 往負方向、34 往正方向，最多約一圈馬達），找到後把位置歸零。method 1／2／3 以 Net IO 輸入當限位與原點開關（09-xx = 26／25／27）。",
        "輸入 method，按「開始 Homing」。37 不轉；33／34 轉動找 Z 相。",
    ),
)
# read with every poll while the torque mode is enabled: torque demand, torque actual, current actual (per mille)
# and the torque limitation status.
TORQUE_READOUT = (0x6074, 0x6077, 0x6078, 0x60CC)


def estimated_output_deg(inc: int) -> float:
    """Output angle from an encoder count. UNVERIFIED: depends on the two ESTIMATE constants above."""
    return inc * 360 / (INC_PER_MOTOR_REV * GEAR_RATIO)


CIA402_LOG_FIELDS = (
    "time",
    "node",
    "event",
    "state",
    "statusword",
    "mode",
    "position",
    "target_reached",
    "center",
    "detail",
)  # column order: docs/CIA402_PAGE.md "CSV log"
CIA402_LOG_MAX = 5_000_000  # bytes; the file then moves to hmi_cia402.csv.1
_cia402_log_lock = threading.Lock()  # the Tk thread, the worker and the stop threads all append here
_cia402_log_warned = False  # the first write failure is printed to stderr; later ones are dropped silently


def cia402_log_path() -> Path:
    """$XDG_STATE_HOME/dexmart/hmi_cia402.csv, default ~/.local/state/dexmart/hmi_cia402.csv.
    Read on every call, so tests can move it."""
    base = os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state"
    return Path(base) / "dexmart" / "hmi_cia402.csv"


def _cia402_log(event, node, center, detail="", reading=None, when=None) -> None:
    """Appends one row. reading is (statusword, mode display, position) from a poll; when defaults to now.
    A write failure is printed once to stderr, then ignored: a log must never break the page or a stop."""
    global _cia402_log_warned
    row = dict.fromkeys(CIA402_LOG_FIELDS, "")
    row.update(
        time=(when or datetime.now()).isoformat(timespec="milliseconds"),
        node=node,
        event=event,
        center="" if center is None else center,
        detail=detail,
    )
    if reading is not None:
        sw, mode, pos = reading
        row.update(
            state=decode_state(sw),
            statusword=f"{sw:04X}h",
            mode=mode,
            position=pos,
            target_reached=1 if sw & (1 << 10) else 0,
        )
    try:
        path = cia402_log_path()
        with _cia402_log_lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.is_file() and path.stat().st_size > CIA402_LOG_MAX:  # keep one old file, drop the rest
                path.replace(path.with_suffix(".csv.1"))
            with open(path, "a", encoding="utf-8", newline="") as f:
                writer = csv.DictWriter(f, CIA402_LOG_FIELDS, lineterminator="\n")
                if f.tell() == 0:
                    writer.writeheader()
                writer.writerow(row)
                f.flush()
    except OSError as exc:
        if not _cia402_log_warned:
            _cia402_log_warned = True
            print(f"hmi_cia402.csv: not written ({exc}); later write errors are not shown", file=sys.stderr)


class Cia402Page(ToolPage):
    """CiA 402 tool window for the current axis, over SDO. Modes are listed on the left (CIA402_MODES).
    While the window is shown and connected, the drive state is read about every
    0.2 s. Halt, Quick stop and Disable Voltage run on a side thread, not the Worker queue (as the app's emergency
    stop does). Enable and Move check app.stop_gen, so a stop that lands first makes them refuse to run.
    Enable records the actual position as the safety window center; Move stays within center +/- N inc.
    The center is cleared when Enable starts and by Disable Voltage, so a failed Enable leaves no window."""

    POLL_MS = 200

    def __init__(self, master, app):
        super().__init__(master, app)
        # set on the worker at the end of a successful Enable; cleared when Enable starts and by Disable Voltage
        self.center: int | None = None
        self._busy = False  # an Enable or Move is queued or running
        self._od_writes = 0
        self._pending = False
        self._job = None
        self._backoff = 0
        self._stop_error = None  # (what, exc) from a stop thread; _tick shows it on the Tk thread
        self._pos = None  # last position shown (None: dashes); the offset estimate is computed from it
        self.torque_cap: int | None = None  # |6071h| allowed in this window, set by a PT Enable
        self.tq_vmax: int | None = None  # speed limit of a torque run (inc/s), set by a PT Enable
        self._info = None  # the 說明 window, one at a time
        self._tq_target = 0  # 6071h asked for (Tk thread writes, the guard thread reads); 0 ends the guard
        self._hm_methods = None  # 60E3h of the enabled drive, read by Enable in Homing (None: not read)
        self._hm_zero = 0  # 6099h sub 2 that Enable set (inc/s); 0: not set
        # a homing run the poll watches: (motor, start time, start position, timeout s, travel inc), else None
        self._hm_run = None
        self._tq_running = False  # a guard thread is alive and will see a new target (under _tq_lock)
        self._tq_lock = threading.Lock()
        self.inputs: dict[str, ttk.Entry] = {}  # the set-point entry of each mode panel but PP (self.target)
        # ttk.Entry and ttk.Label widgets only: this page holds no tk.StringVar (read on the worker would be unsafe)
        self.readout: dict[str, ttk.Label] = {}

        self.visible = False  # set by Cia402Window: the drive is read only while the window is shown
        self.mode_key = "pp"

        bar = ttk.Frame(self)
        bar.pack(fill="x")
        stops = ttk.Frame(bar)
        stops.pack(side="right")  # packed first: a narrow window cuts the other buttons, never the stops
        ttk.Button(bar, text=T("Prepare"), command=self.do_prepare).pack(side="left")
        self.enable_btn = ttk.Button(bar, text=T("Enable"), style="Accent.TButton", command=self.do_enable)
        self.enable_btn.pack(side="left", padx=6)
        ttk.Button(bar, text=T("Fault reset"), command=self.do_fault_reset).pack(side="left")
        for text, cmd in (
            (T("Halt"), self.do_halt),
            (T("Quick stop"), self.do_quick_stop),
            (T("Disable Voltage"), self.do_disable_voltage),
            ("■ " + T("緊急停止 (Esc)"), app.emergency_stop),
        ):
            tk.Button(
                stops,
                text=text,
                command=cmd,
                fg=theme.ON_ACCENT,
                bg=theme.STOP_BG,
                activebackground=theme.STOP_BG,
                activeforeground=theme.ON_ACCENT,
                font=("TkHeadingFont", 11),
                padx=10,
                pady=3,
            ).pack(side="left", padx=(6, 0))

        body = ttk.Frame(self)
        body.pack(fill="both", expand=True, pady=(10, 0))

        modes = ttk.LabelFrame(body, text=T("模式"), padding=8)
        modes.pack(side="left", fill="y")
        self.mode_buttons: dict[str, ttk.Button] = {}
        for key, _number, title, *_ in CIA402_MODES:
            b = ttk.Button(modes, text=T(title), width=24, command=lambda k=key: self.pick_mode(k))
            b.pack(fill="x", pady=(0, 4))
            self.mode_buttons[key] = b

        status = ttk.LabelFrame(body, text=T("驅動器狀態"), padding=10)
        status.pack(side="right", fill="y")
        rows = (
            ("state", T("狀態")),
            ("sw", T("Statusword（6041h）")),
            ("mode", T("Mode display（6061h）")),
            ("pos", T("位置（6064h）")),
            ("deg", T("估算輸出角度")),
            ("reached", T("目標到達（6041h bit 10）")),
            ("homing", T("Homing 狀態")),
            ("torque", T("力矩（‰）：命令 6074h／實際 6077h／電流 6078h")),
            ("emcy", T("最後 EMCY")),
        )
        for r, (key, label) in enumerate(rows):
            ttk.Label(status, text=label, style="Muted.TLabel").grid(row=2 * r, column=0, sticky="w")
            value = ttk.Label(status, text="—", font=(app.fonts["mono"], 11))
            value.grid(row=2 * r + 1, column=0, sticky="w", pady=(0, 6))
            self.readout[key] = value

        center = ttk.Frame(body, padding=(12, 0))
        center.pack(side="left", fill="both", expand=True)
        head = ttk.Frame(center)
        head.pack(fill="x")
        self.mode_title = ttk.Label(head, text="", font=("TkHeadingFont", 13))
        self.mode_title.pack(side="left")
        ttk.Button(head, text=T("模式說明"), command=self.do_info).pack(side="right")
        area = ttk.Frame(center)
        area.pack(fill="x")
        self.panels: dict[str, ttk.Frame] = {}
        for key, *_, hint in CIA402_MODES:
            self.panels[key] = self._mode_panel(area, key, hint)
        self._limits_panel(center)
        self.pick_mode("pp")

    def _mode_panel(self, parent, key, hint) -> ttk.Frame:
        """One frame per mode, shown by pick_mode: the set-point row and one line on how to use it."""
        panel = ttk.Frame(parent)
        rows = {
            "pp": (T("移動（絕對位置，inc）"), T("目標位置 (inc)"), ((T("Move"), self.do_move),)),
            "hm": (T("原點復歸"), T("Homing method（6098h）"), ((T("開始 Homing"), self.do_homing),)),
        }
        for k, frame_title, label in (
            ("pv", T("目標速度（60FFh）"), T("目標速度 (inc/s)")),
            ("pt", T("目標力矩（6071h）"), T("目標力矩 (‰)")),
        ):
            rows[k] = (
                frame_title,
                label,
                ((T("送出"), self.do_setpoint), (T("歸零"), lambda: self.do_setpoint(zero=True))),
            )
        frame_title, label, buttons = rows[key]
        box = ttk.LabelFrame(panel, text=frame_title, padding=10)
        box.pack(fill="x", pady=(10, 0))
        ttk.Label(box, text=label, width=22).grid(row=0, column=0, sticky="w")
        entry = ttk.Entry(box, width=12)
        entry.grid(row=0, column=1, sticky="w", padx=8)
        for col, (text, cmd) in enumerate(buttons, start=2):
            style = "Accent.TButton" if col == 2 else "TButton"
            ttk.Button(box, text=text, style=style, command=cmd).grid(row=0, column=col, padx=(0, 6))
        if key == "pp":
            self.target = entry
            self.target_deg = ttk.Label(box, text="", style="Muted.TLabel")
            self.target_deg.grid(row=1, column=0, columnspan=4, sticky="w", pady=(4, 0))
        else:
            self.inputs[key] = entry
            if key == "hm":
                entry.insert(0, "37")
        ttk.Label(panel, text=T(hint), style="Muted.TLabel", wraplength=theme.em(37), justify="left").pack(
            anchor="w", pady=(6, 0)
        )
        return panel

    def _limits_panel(self, parent) -> None:
        """Applied by Enable. pick_mode shows only the rows the mode uses; the range stands next to each field."""
        limits = ttk.LabelFrame(parent, text=T("限制（Enable 時套用）"), padding=10)
        limits.pack(fill="x", pady=(10, 0))
        self.window_inc = ttk.Entry(limits, width=10)
        self.vmax_inc = ttk.Entry(limits, width=10)
        self.acc_inc = ttk.Entry(limits, width=10)
        self.torque_pm = ttk.Entry(limits, width=10)
        self.tq_vmax_inc = ttk.Entry(limits, width=10)
        self.hm_timeout_s = ttk.Entry(limits, width=10)
        self.hm_travel_inc = ttk.Entry(limits, width=10)
        self._limit_rows = []  # (widgets of one row, the modes that use it)
        for r, (label, entry, default, top, modes) in enumerate(
            (
                (T("安全窗口 ±N (inc)"), self.window_inc, WINDOW_DEFAULT, WINDOW_MAX, ("pp",)),
                (T("速度上限 vmax (inc/s)"), self.vmax_inc, VMAX_DEFAULT, VMAX_MAX, ("pp", "pv", "hm")),
                (T("加減速 (inc/s²)"), self.acc_inc, ACC_DEFAULT, ACC_MAX, ("pp", "pv")),
                (T("力矩上限 (‰)"), self.torque_pm, TORQUE_DEFAULT, TORQUE_MAX, ("pt",)),
                (T("力矩模式速度上限 (inc/s)"), self.tq_vmax_inc, TQ_VMAX_DEFAULT, TQ_VMAX_MAX, ("pt",)),
                (T("Homing 逾時 (秒)"), self.hm_timeout_s, HM_TIMEOUT_DEFAULT, HM_TIMEOUT_MAX, ("hm",)),
                (T("Homing 行程上限 (inc)"), self.hm_travel_inc, HM_TRAVEL_DEFAULT, HM_TRAVEL_MAX, ("hm",)),
            )
        ):
            name = ttk.Label(limits, text=label, width=22)
            name.grid(row=r, column=0, sticky="w", pady=2)
            entry.insert(0, str(default))
            entry.grid(row=r, column=1, sticky="w", padx=8)
            span = ttk.Label(limits, text=f"1～{top}", style="Muted.TLabel")
            span.grid(row=r, column=2, sticky="w")
            self._limit_rows.append(((name, entry, span), modes))
        self.center_text = ttk.Label(limits, text="", style="Muted.TLabel")
        self.center_text.grid(row=7, column=0, columnspan=3, sticky="w", pady=(6, 0))

    def do_info(self) -> None:
        """Notes on the shown mode and what to know before using it, kept out of the window itself."""
        key = self.mode_key
        _key, number, title, record, _hint = next(m for m in CIA402_MODES if m[0] == key)
        notes = []
        if key == "pp":
            notes += [
                T("只支援絕對位置移動，不支援相對移動。"),
                T("Enable 時把目前位置記為安全窗口中心，之後只能移到中心 ± N inc 之內。"),
            ]
        if key in ("pv", "pt"):
            notes.append(T("目標會一直維持，直到按「歸零」或任一紅色停止鍵。"))
        if key == "pt":
            notes += [
                T(
                    "速度到「力矩模式速度上限」的一半開始減力矩，到上限時力矩為 0；超過 1.5 倍時歸零並送 Quick stop。"
                ),
                T("限速由本程式執行：程式關閉或 CAN 斷線時，驅動器會保持最後的力矩。"),
                T("力矩模式不保持位置：Enable 後軸可以自由轉動；「歸零」只放掉力矩，不煞車，有負載會落下。"),
                T("Enable 時 Kp／Ks（參數 07-21、07-22）必須是 0，否則拒絕。"),
            ]
        notes += [
            T("限制欄位超出範圍會拒絕，不會自動截斷。"),
            T("Halt 後驅動器仍是 operation enabled：要先按 Disable Voltage，才能再 Enable。"),
            T(
                "估算輸出角度以 {inc} inc/馬達圈、減速比 {gear} 計算，僅供參考。",
                inc=INC_PER_MOTOR_REV,
                gear=GEAR_RATIO,
            ),
        ]
        if self._info is not None and self._info.winfo_exists():
            self._info.destroy()
        self._info = NoteWindow(
            self,
            f"{T(title)}　6060h = {number}",
            ((T("說明"), _sentences(T(record))), (T("注意事項"), notes)),
        )

    def pick_mode(self, key: str) -> None:
        """Shows one mode's panel. Refused while the drive may be energized: the mode is set by Enable."""
        if key != self.mode_key and (self._busy or (self.active() and not self.app.unrestricted)):
            return self._warn(T("CiA 402 仍啟用或有指令未完成，請先按 Disable Voltage 再切換模式。"))
        self.mode_key = key
        for k, panel in self.panels.items():
            panel.pack_forget()
            self.mode_buttons[k].configure(style="Accent.TButton" if k == key else "TButton")
        _key, number, title, *_ = next(m for m in CIA402_MODES if m[0] == key)
        self.panels[key].pack(fill="both", expand=True)
        for widgets, modes in self._limit_rows:
            for w in widgets:
                w.grid() if key in modes else w.grid_remove()
        self.mode_title.configure(text=f"{T(title)}　6060h = {number}")
        if self.visible:  # another panel may need more room
            theme.keep_content_size(self.winfo_toplevel())

    def shown(self) -> bool:
        return self.visible

    # connection: App.select_axis and the connect/disconnect paths call these like every other page
    def on_connected(self, motor):
        super().on_connected(motor)
        self.center = None
        self._backoff = 0
        self._set_center_text()
        self._show(motor)
        if self._job is None:
            self._tick()

    def on_disconnected(self):
        self._report_stop_error()  # a stop that failed just before the disconnect is still shown
        if self._job is not None:
            self.after_cancel(self._job)
            self._job = None
        self._tq_target = 0
        super().on_disconnected()
        self.center = None
        self._set_center_text()
        self._show(None)

    def active(self) -> bool:
        if self._busy or self._od_writes:
            return True
        return self.motor is not None and self.motor.cia402().enabled

    def hold_for_od_write(self):
        self._od_writes += 1

        def release(_result=None):
            self._od_writes -= 1

        return release

    # polling: no SDO read while the tab is hidden or the motor is gone
    def _tick(self):
        self._job = None
        self._report_stop_error()
        if self.motor is None:
            return
        self._show_target_deg()  # refreshed on the tick (no Tk trace callback on the target entry)
        self._show_deg()  # the offset estimate too, so a new Enable or Disable Voltage shows within one tick
        if self.shown() and not self._pending:
            self._poll()
        self._job = self.after(self.POLL_MS * (1 + self._backoff), self._tick)

    def _report_stop_error(self):
        """A failed stop is shown as a box: a status-bar note would be overwritten by the next poll (about 0.2 s)."""
        if self._stop_error is not None:
            what, exc = self._stop_error
            self._stop_error = None
            messagebox.showerror(T("CiA 402"), T("{what} 失敗：{e}", what=what, e=describe(exc)), parent=self)

    def _poll(self):
        m = self.motor
        self._pending = True

        def read():
            at = time.monotonic()  # the homing guard skips a reading taken before its run started
            c = m.cia402()
            sw, mode, pos = c.statusword(), c.mode_display(), c.position()
            torque = None
            if mode in (PROFILE_TORQUE, BASIC_JOINT) and decode_state(sw) == "operation_enabled":
                try:
                    torque = tuple(c.read_object(index) for index in TORQUE_READOUT)
                except (SdoAbortError, SdoProtocolError):
                    pass  # an object this drive lacks or sizes differently: the row stays empty, the poll goes on
            return sw, mode, pos, torque, at

        def done(result):
            self._pending = False
            if isinstance(result, JobCancelled) or self.motor is not m:
                return
            if isinstance(result, BaseException):
                self._backoff = min(self._backoff + 1, 5)  # keep trying, slower (as MonitorPage)
                _cia402_log(
                    "poll_error", m.node, self.center, detail=f"error: {type(result).__name__}: {result}"
                )
                return
            self._backoff = 0
            self._show(m, *result[:4])
            self._homing_guard(m, result[0], result[2], result[4])
            torque = result[3]
            detail = "" if torque is None else "tq demand={} actual={} current={} lim={:02X}h".format(*torque)
            _cia402_log("poll", m.node, self.center, detail=detail, reading=result[:3])

        self.app.worker.submit(read, done, done)

    def _homing_guard(self, m, sw: int, pos: int, at: float) -> None:
        """Quick stop when a homing run takes too long or travels too far (Tk thread, from the poll, so only
        while the window is shown). The travel is not compared once the drive reports the home: 6064h then
        counts from the new zero (bench 2026-11-16)."""
        run = self._hm_run
        if run is None or run[0] is not m or at < run[1]:  # a reading from before the start says nothing
            return
        _m, t0, p0, timeout, travel = run
        status = homing_status(sw)
        if decode_state(sw) != "operation_enabled" or status in ("attained", "error_moving", "error_stopped"):
            self._hm_run = None  # done, failed, or the drive is no longer enabled
            return
        if time.monotonic() - t0 > timeout:
            why = T("Homing 超過 {s} 秒沒有完成：已送出 Quick stop。", s=timeout)
        elif status != "attained_target_not_reached" and abs(pos - p0) > travel:
            why = T("Homing 走了超過 {n} inc 沒有完成：已送出 Quick stop。", n=travel)
        else:
            return
        self.do_quick_stop()  # clears _hm_run
        # ponytail: a box opened inside a worker callback holds Worker._pump (no poll, no result) until it
        # closes; after() keeps this one out of the callback. Other error boxes from done callbacks still do.
        self.after(0, self._warn, why)

    def _show(self, m, sw=None, mode=None, pos=None, torque=None):
        """Dashes unless a reading is given. The last EMCY is read here on the Tk thread (no SDO)."""
        r = self.readout
        self._pos = pos
        if sw is None:
            for label in r.values():
                label.configure(text="—")
        else:
            r["state"].configure(text=decode_state(sw))
            r["sw"].configure(text=f"{sw:04X}h")
            r["mode"].configure(text=f"{mode} ({MODES.get(mode, '—')})")
            r["pos"].configure(text=f"{pos} inc")
            r["reached"].configure(text=T("是") if sw & (1 << 10) else T("否"))
            r["homing"].configure(text=homing_status(sw) if mode == HOMING else "—")
            r["torque"].configure(
                text="—" if torque is None else "{} / {} / {}　60CCh = {:02X}h".format(*torque)
            )
        self._show_deg()
        emcy = m.last_emcy if m is not None else None
        r["emcy"].configure(text=f"{emcy.error_code:04X}h" if emcy is not None else T("無"))

    def _offset_text(self, inc: int) -> str:
        """inc from the safety-window center, with its output-angle estimate (UNVERIFIED).
        "—" while no center is set."""
        if self.center is None:
            return "—"
        off = inc - self.center
        return T(
            "相對中心 {x} inc ≈ {y}°（估算值，僅供參考）",
            x=f"{off:+d}",
            y=f"{estimated_output_deg(off):+.2f}",
        )

    def _show_deg(self):
        self.readout["deg"].configure(text="—" if self._pos is None else self._offset_text(self._pos))
        # this text gets long once a center is set and widens the status column: grow the window with it, or
        # the set-point row loses its last button (bench 2026-11-12: 歸零 was cut off after Enable)
        top = self.winfo_toplevel()
        if self.visible and top.winfo_reqwidth() > top.winfo_width():
            theme.keep_content_size(top)

    def _show_target_deg(self):
        try:
            target = int(self.target.get())
        except ValueError:
            self.target_deg.configure(text="")
            return
        self.target_deg.configure(text=self._offset_text(target))

    def _set_center_text(self):
        if self.center is None:
            self.center_text.configure(text=T("尚未 Enable：沒有安全窗口中心"))
        else:
            self.center_text.configure(text=T("安全窗口中心 {c} inc（Enable 時記錄）", c=self.center))

    def _warn(self, text: str) -> None:
        log.info("cia402 warning", text=text)  # a box hidden behind another window still leaves a trace
        self.app.warn(T("CiA 402"), text, parent=self)

    def _error(self, title: str, exc: BaseException) -> None:
        messagebox.showerror(title, describe(exc), parent=self)

    def _logged(self, event: str, m, start: str, fn):
        """Worker job wrapper: logs start when the job begins, then ok or error. The error is re-raised, so
        the page's own callbacks still show it. A queued job dropped by the emergency stop logs nothing."""

        def job():
            _cia402_log(event, m.node, self.center, detail=start)
            try:
                result = fn()
            except Exception as exc:
                _cia402_log(event, m.node, self.center, detail=f"error: {type(exc).__name__}: {exc}")
                log.info(f"cia402 {event}", node=m.node, detail=start, error=f"{type(exc).__name__}: {exc}")
                raise
            _cia402_log(event, m.node, self.center, detail="ok")
            log.info(f"cia402 {event}", node=m.node, detail=start, ok=True)
            return result

        return job

    # Prepare and Fault reset: Worker jobs, no motion
    def do_prepare(self):
        m = self.app.require_motor()
        if m is None:
            return
        self.app.run(
            self._logged("prepare", m, "start", m.cia402().prepare),
            lambda state: self.app.note(T("CiA 402 已 Prepare：{s}", s=state), theme.OK),
            T("Prepare"),
        )

    def do_fault_reset(self):
        """Fault reset cannot energize the drive (it lands in switch on disabled): no confirmation."""
        m = self.app.require_motor()
        if m is None:
            return
        if not m.cia402().prepared:  # bench 2026-11-16: the SDK's "call prepare() first" reached the operator
            return self._warn(T("請先 Prepare"))
        self.app.run(
            self._logged("fault_reset", m, "start", m.cia402().fault_reset),
            lambda _r: self.app.note(T("已送出 {what}", what=T("Fault reset")), theme.OK),
            T("Fault reset"),
        )

    def do_enable(self):
        """Walk shutdown -> switch on -> enable operation in the chosen mode, with that mode's setup first.
        Confirmed. The window center is recorded here, on the worker, at the end of a successful walk."""
        m = self.app.require_motor()
        if m is None:
            return
        c = m.cia402()
        if self._busy:
            return self._warn(T("上一個 CiA 402 指令還沒完成，請稍候。"))
        free = self.app.unrestricted
        if c.enabled and (self._hm_run or not free):  # this Enable ends the homing watch: never during a run
            return self._warn(T("CiA 402 仍啟用：請先按 Disable Voltage。"))
        if not c.prepared:
            return self._warn(T("請先 Prepare"))
        if self.app.refuse_beside_minimaster(T("CiA 402 Enable")):
            return
        key = self.mode_key
        _key, number, title, *_ = next(x for x in CIA402_MODES if x[0] == key)
        try:
            # only the fields this mode applies are checked: a blank unused field never blocks an Enable
            vmax = (
                int_in(self.tq_vmax_inc.get(), 1, TQ_VMAX_MAX, T("力矩模式速度上限 (inc/s)"), free=free)
                if key == "pt"
                else int_in(self.vmax_inc.get(), 1, VMAX_MAX, T("速度上限 vmax (inc/s)"), free=free)
            )
            acc = (
                int_in(self.acc_inc.get(), 1, ACC_MAX, T("加減速 (inc/s²)"), free=free)
                if key in ("pp", "pv")
                else None
            )
            torque = (
                int_in(self.torque_pm.get(), 1, TORQUE_MAX, T("力矩上限 (‰)"), free=free)
                if key == "pt"
                else None
            )
        except ValueError as exc:
            return self._warn(str(exc))
        gen = self.app.stop_gen
        if not self.app.confirm(
            T("CiA 402 Enable"),
            T(
                "馬達會激磁並可能出力，請確認軸周圍淨空。\n\nCiA 402 Enable：模式 {mode}（{n}）\n{limits}。\n目前位置會成為安全窗口中心。",
                mode=T(title),
                n=number,
                limits=self._limits_text(key, vmax, acc, torque),
            ),
            m,
        ) or not self.app.still_free_after_confirm(T("CiA 402 Enable"), m, gen):
            return
        if self.app.refuse_beside_minimaster(T("CiA 402 Enable")):
            return
        self._busy = True
        self.app.minimaster.hand_back_cia402(m.node)

        self._hm_run = None  # a homing watch never outlives its Enable

        def job():
            self.center = None  # the old window is void from here on: a failed walk must not keep it
            self._tq_target = 0  # a guard left from the last Enable ends before this one
            self.torque_cap = self.tq_vmax = None

            def check():  # a stop that landed first (or during the walk) ends the Enable
                if self.app.stop_gen != gen:
                    raise SafetyError(T("已按停止：CiA 402 沒有 Enable。"))

            try:
                check()
                cap = None
                if key == "pt":  # read before anything is written: no cap, no Enable
                    limit, limited = c.torque_limit(), not self.app.unrestricted
                    if limit is None and limited:
                        raise SafetyError(
                            T("驅動器的 6072h（最大扭矩）是 0 或讀不到：沒有力矩上限，不能 Enable PT。")
                        )
                    cap = torque if limit is None else min(torque, limit)
                    # the speed limit of these modes lives in this program: without the drive's own CAN
                    # timeout a crash or a pulled cable leaves the last torque on (bench 2026-11-16: with
                    # 05-23 = 500 the drive faults 0.5 s after the last frame). RAM only says it was written:
                    # whether Configure applied it cannot be read
                    if limited and m.read_raw("05-23", "ram") == 0:
                        raise SafetyError(
                            T(
                                "05-23（CAN 通訊逾時）是 0：程式關閉或 CAN 斷線時驅動器會保持最後的力矩。請把 05-23 設成非 0（例如 500）並按 Configure，再 Enable PT。"
                            )
                        )
                else:  # PT has no velocity set-point: its vmax is the window's own speed limit
                    c.set_velocity_limit(vmax)
                c.set_mode(number, confirm=True)
                check()
                if key == "pp":
                    c.set_profile(velocity=vmax, acceleration=acc, deceleration=acc, confirm=True)
                elif key == "pv":
                    c.set_profile(acceleration=acc, deceleration=acc, confirm=True)
                elif key == "hm":
                    c.set_homing_speeds(vmax, max(1, vmax // 4), confirm=True)
                    self._hm_zero = max(1, vmax // 4)
                    try:  # do_homing refuses a method the drive does not list
                        self._hm_methods = c.homing_methods()
                    except SdoAbortError:  # a firmware without 60E3h: the drive decides
                        self._hm_methods = None
                check()
                c.enable_operation(confirm=True, stop=check)
                pos = c.position()
                check()
                self.torque_cap = cap
                self.tq_vmax = vmax if cap is not None else None
                self.center = pos  # set on the worker so a Move queued right behind sees the new center
                return pos
            finally:  # a stop during the job is undone even when the walk raised, as MitPage.enable does
                if self.app.stop_gen != gen:
                    c.disable_voltage()

        def done(result):
            self._busy = False
            if isinstance(result, JobCancelled):
                return  # dropped by the emergency stop, which already sent the stops
            if isinstance(result, BaseException):
                self._error(T("CiA 402 Enable"), result)
            else:
                self.app.note(T("CiA 402 已 Enable：安全窗口中心 {c} inc", c=result), theme.OK)
            self._set_center_text()

        detail = f"start mode={number} vmax={vmax} acc={acc} torque={torque}"
        self.app.worker.submit(self._logged("enable", m, detail, job), done, done)

    @staticmethod
    def _limits_text(key: str, vmax: int, acc: int, torque: int) -> str:
        """Only the limits Enable applies in this mode."""
        if key == "pt":
            return (
                T("力矩上限 {t}‰（1‰ = 額定力矩的 0.1%）；速度上限 {v} inc/s；Kp = Ks = 0", t=torque, v=vmax)
                + "\n"
                + T("力矩模式不保持位置：Enable 後軸可以自由轉動，有負載會落下")
            )
        parts = [T("速度上限 {v} inc/s", v=vmax)]
        if key in ("pp", "pv"):
            parts.append(T("加減速 {a} inc/s²", a=acc))
        else:
            parts.append(T("Homing 速度 {s}／{z} inc/s", s=vmax, z=max(1, vmax // 4)))
        return "；".join(parts)

    def _submit(
        self,
        m,
        event: str,
        detail: str,
        title: str,
        fn,
        ok_text: str,
        *,
        zero=False,
        setpoint=False,
    ) -> None:
        """Worker job for a set-point: refused if a stop landed since the click; fn gets a stopped() check.
        A zero is never refused here: stop_gen also counts stops that are not CiA 402 stops (MIT Disable), and
        the SDK refuses the write by itself after a CiA 402 stop. A velocity or torque set-point that fails
        (setpoint=True) ends in a quick stop when no stop is in effect: its write may have reached the drive,
        or the zero did not, and nothing else would bring the target back to 0."""
        gen = self.app.stop_gen
        self._busy = True

        def job():
            if self.app.stop_gen != gen and not zero:
                raise SafetyError(T("已按停止：未送出。"))
            return fn(lambda: self.app.stop_gen != gen)

        def done(result):
            self._busy = False
            if isinstance(result, JobCancelled):
                return
            if isinstance(result, BaseException):
                c = m.cia402()
                if setpoint and c.enabled and not c.stopped:
                    self.do_quick_stop()  # before the dialog: it blocks until the operator answers
                    self.app.note(T("目標沒有送達：已送出 Quick stop"), theme.DANGER)
                # after(): a box inside this callback would hold Worker._pump, and with it the poll and the
                # homing guard of a run whose start word may have gone out
                self.after(0, self._error, title, result)
            else:
                self.app.note(ok_text, theme.OK)

        self.app.worker.submit(self._logged(event, m, detail, job), done, done)

    def _enabled_motor(self, *, zero: bool = False):
        """The motor when a set-point may be sent now; None after showing why not. A zero is never held back by
        a set-point still on its way: it is queued behind it."""
        m = self.app.require_motor()
        if m is None:
            return None
        if self._busy and not zero:
            return self._warn(T("上一個 CiA 402 指令還沒完成，請稍候。"))
        if not m.cia402().enabled:
            return self._warn(T("請先 Enable"))
        return m

    def _beside_minimaster(self) -> bool:
        return self.app.refuse_beside_minimaster(T("CiA 402"), box=False)

    def do_setpoint(self, zero: bool = False):
        """PV 60FFh or PT 6071h, within the caps applied at Enable. The set-point stays until 歸零 or a
        stop. Zero is sent without asking."""
        key = self.mode_key
        m = self._enabled_motor(zero=zero)
        if m is None:
            return
        c = m.cia402()
        torque = key == "pt"
        name = T("目標力矩 (‰)") if torque else T("目標速度 (inc/s)")
        cap = self.torque_cap if torque else c.max_velocity
        if cap is None:
            return self._warn(T("請先 Enable"))
        try:
            value = 0 if zero else int_in(self.inputs[key].get(), -cap, cap, name)
        except ValueError as exc:
            return self._warn(str(exc))
        unit = "‰" if torque else " inc/s"
        if torque and value and c.stopped:  # the guard would end at once and the note would still say sent
            return self._warn(T("已送過停止：請先按 Disable Voltage 再 Enable，才能送出力矩。"))
        if value and (
            self._beside_minimaster()
            or not self.app.confirm(
                T("CiA 402"),
                T(
                    "送出{name} = {v}{u}？\n會一直維持，直到按「歸零」或任一紅色停止鍵。\n請確認軸周圍淨空。",
                    name=name,
                    v=value,
                    u=unit,
                ),
            )
            or self._beside_minimaster()
        ):
            return
        ok_text = T("已送出{name} = {v}{u}", name=name, v=value, u=unit)
        if torque:
            with self._tq_lock:  # the guard follows the target; 0 ends it, and it writes 6071h = 0
                self._tq_target = value
                start = bool(value) and not self._tq_running
                self._tq_running = self._tq_running or start
            if value:
                vmax, slope = self.tq_vmax, PT_SLOPE
                _cia402_log("torque", m.node, self.center, detail=f"start {value} vmax={vmax} slope={slope}")
                log.info("cia402 torque", node=m.node, target=value, vmax=vmax, slope=slope)
                if start:
                    threading.Thread(
                        target=self._torque_guard, args=(m, c, vmax, slope, self.app.stop_gen), daemon=True
                    ).start()
                return self.app.note(ok_text, theme.OK)

        def zero_torque():
            try:
                c.zero_torque()
            except Exception:
                if c.enabled:  # also after a Halt: 6071h may still hold the torque, and Halt does not brake
                    c.disable_voltage()
                raise

        send = zero_torque if torque else c.zero_velocity
        self._submit(
            m,
            "torque" if torque else "velocity",
            f"start {value}",
            T("CiA 402"),
            lambda _stopped: send() if not value else c.set_velocity(value, confirm=True),
            ok_text,
            zero=not value,
            setpoint=True,
        )

    def _torque_guard(self, m, c, vmax: int, slope: int, gen: int) -> None:
        """Daemon thread, alive while a PT torque is on (not the worker: the polls go on beside it).
        6071h = 0 is written however it ends (Halt keeps operation enabled and does not brake in mode -1:
        bench 2026-11-12). A failure also sends a quick stop, or Disable Voltage when that 0 could not be
        written (a stop may already be in effect then, and the SDK blocks later writes), and _tick shows a box."""

        def stopped():
            return self.app.stop_gen != gen

        try:
            while True:
                self._torque_loop(m, c, vmax, slope, stopped)
                c.zero_torque()
                with self._tq_lock:  # a target set while that zero went out starts the loop again
                    if not self._tq_target or stopped() or c.stopped:
                        self._tq_running = False
                        break
            _cia402_log("torque", m.node, self.center, detail="ended, 6071h = 0")
        except SessionClosedError:  # disconnecting: Controller.close() has sent Disable Voltage
            with self._tq_lock:
                self._tq_running = False
        except Exception as exc:
            stop = "quick_stop"
            try:
                c.zero_torque()
            except Exception as zero_exc:
                stop = "disable_voltage"  # 6071h may still hold the torque: cut the power stage
                log.info(
                    "cia402 torque zero failed", node=m.node, error=f"{type(zero_exc).__name__}: {zero_exc}"
                )
            if c.enabled and (stop == "disable_voltage" or not c.stopped):
                try:
                    getattr(c, stop)()
                except Exception as stop_exc:
                    log.info(
                        f"cia402 {stop} failed", node=m.node, error=f"{type(stop_exc).__name__}: {stop_exc}"
                    )
            _cia402_log("torque", m.node, self.center, detail=f"error: {type(exc).__name__}: {exc}; {stop}")
            log.info("cia402 torque", node=m.node, error=f"{type(exc).__name__}: {exc}", stop=stop)
            self._stop_error = (T("目標力矩 (‰)"), exc)
            with self._tq_lock:
                self._tq_running = False

    def _torque_loop(self, m, c, vmax: int, slope: int, stopped) -> None:
        """Follows self._tq_target until it is 0 or a stop is sent. 6071h goes to the target (at `slope`
        per mille/s) and is scaled down to 0 over the top TQ_FADE of `vmax` as the speed (6064h differences)
        nears it, so what is sent is always between 0 and the target. Above TQ_TRIP x vmax it raises."""
        sent, goal = 0, 0.0
        last_pos = c.position()
        last_t = log_at = (
            time.monotonic()
        )  # taken after the read: a wait for the SDO lock is not counted twice
        while not (stopped() or c.stopped):
            target = self._tq_target
            if not target:
                break
            time.sleep(TQ_PERIOD)
            pos = c.position()
            now = time.monotonic()
            dt = now - last_t
            speed = (pos - last_pos) / dt
            last_pos, last_t = pos, now
            if abs(speed) > TQ_TRIP * vmax:
                raise SafetyError(
                    T(
                        "速度 {s} inc/s 超過上限 {m} inc/s 的 1.5 倍：力矩已歸零，接著送出 Quick stop。",
                        s=round(speed),
                        m=vmax,
                    )
                )
            step = slope * dt
            goal += max(-step, min(step, target - goal))
            sign = 1 if goal > 0 else -1
            fade = (vmax - speed * sign) / (vmax * TQ_FADE)
            want = int(goal * min(1.0, max(0.0, fade)))
            if want != sent:
                try:
                    c.set_torque(want, confirm=True)
                except SafetyError:
                    # a stop or a zero landed after the loop check (bench 2026-11-12: Halt): a normal end
                    if c.stopped or not self._tq_target:
                        break
                    raise
                sent = want
            if now >= log_at:
                log_at = now + self.POLL_MS / 1000
                _cia402_log(
                    "torque_run",
                    m.node,
                    self.center,
                    detail=f"tq target={target} sent={sent} speed={round(speed)}",
                )

    def do_homing(self):
        m = self._enabled_motor()
        if m is None:
            return
        try:
            method = int_in(self.inputs["hm"].get(), -128, 127, T("Homing method（6098h）"))
        except ValueError as exc:
            return self._warn(str(exc))
        free = self.app.unrestricted
        if self._hm_methods is not None and method not in self._hm_methods and not free:
            return self._warn(
                T(
                    "驅動器不支援 Homing method {n}。支援的 method：{list}",
                    n=method,
                    list=", ".join(map(str, self._hm_methods)),
                )
            )
        try:
            timeout = int_in(self.hm_timeout_s.get(), 1, HM_TIMEOUT_MAX, T("Homing 逾時 (秒)"), free=free)
            travel = int_in(self.hm_travel_inc.get(), 1, HM_TRAVEL_MAX, T("Homing 行程上限 (inc)"), free=free)
        except ValueError as exc:
            return self._warn(str(exc))
        if method == 37:
            what = T("method 37 把目前位置設為 0，馬達不轉。")
        elif method in (33, 34):
            what = T(
                "method {n} 只找編碼器 Z 相：馬達以 Homing 速度轉動，最多約一圈馬達，找到後位置歸零。33 往負方向，34 往正方向。",
                n=method,
            )
            if (
                self._hm_zero
            ):  # bench 2026-11-16: 34 crept at 6099h sub 2 (250 inc/s at vmax 1000), 80 s a turn
                what += "\n" + T(
                    "找 Z 相的速度是 vmax ÷ 4 = {z} inc/s：以一圈馬達 20000 inc 估算，最多約 {s} 秒。",
                    z=self._hm_zero,
                    s=-(-20000 // self._hm_zero),
                )
        elif method in (
            1,
            2,
            3,
        ):  # bench 2026-11-17 (PJI106): Net IO inputs as the switches, 09-xx = 26 / 25 / 27
            what = {
                1: T(
                    "method 1 往負方向找負限位開關：開關 ON 後反轉，OFF 後停在第一個 Z 相。沒有開關訊號時，馬達會一直轉，直到按停止。"
                ),
                2: T(
                    "method 2 往正方向找正限位開關：開關 ON 後反轉，OFF 後停在第一個 Z 相。沒有開關訊號時，馬達會一直轉，直到按停止。"
                ),
                3: T(
                    "method 3 往正方向找原點開關：開關 ON 後反轉，OFF 後停在第一個 Z 相。開始時開關已經 ON，會直接往負方向。沒有開關訊號時，馬達會一直轉，直到按停止。"
                ),
            }[method]
        else:
            what = T(
                "method {n} 要接限位或原點開關。沒有接開關時，馬達會一直轉，直到按停止。",
                n=method,
            )
        if method != 37:
            what += "\n" + T(
                "超過 {s} 秒或走超過 {n} inc 還沒完成時，程式會送出 Quick stop。", s=timeout, n=travel
            )
        if (
            self._beside_minimaster()
            or not self.app.confirm(
                T("CiA 402"),
                T("開始 Homing（method {n}）？", n=method) + f"\n{what}\n" + T("請確認軸周圍淨空。"),
            )
            or self._beside_minimaster()
        ):
            return
        c = m.cia402()

        def start(stopped):
            # bench 2026-11-17: a second homing in the same Enable showed bit 12 (attained) from its first poll,
            # so the travel check never ran and method 1 went 307000 inc. A new Enable clears the bit.
            if method != 37 and c.statusword() & 0x1000:
                raise SafetyError(
                    T("上一次 Homing 的完成狀態還在：請先 Disable voltage 再 Enable，然後再開始 Homing。")
                )
            p0 = c.position()
            if stopped():  # any stop since the click (MIT Disable too, which the SDK does not see here)
                raise SafetyError(T("已按停止：未送出。"))
            if method != 37:  # 37 does not move
                # before the start word: when its answer is lost the drive may be homing all the same
                self._hm_run = (m, time.monotonic(), p0, timeout, travel)
            try:
                c.start_homing(method, confirm=True)
            except (SafetyError, SdoAbortError):  # refused: nothing started
                self._hm_run = None
                raise

        self._submit(
            m,
            "homing",
            f"start method={method}",
            T("CiA 402"),
            start,
            T("已送出 {what}", what=T("開始 Homing")),
        )

    def do_move(self):
        """Absolute PP move, only inside center +/- N. Refused (nothing sent) outside the window or without Enable."""
        m = self.app.require_motor()
        if m is None:
            return
        c = m.cia402()
        if self._busy:
            return self._warn(T("上一個 CiA 402 指令還沒完成，請稍候。"))
        try:
            free = self.app.unrestricted
            window = int_in(self.window_inc.get(), 1, WINDOW_MAX, T("安全窗口 ±N (inc)"), free=free)
            target = int_in(self.target.get(), POS_MIN, POS_MAX, T("目標位置 (inc)"))
        except ValueError as exc:
            return self._warn(str(exc))
        center = self.center
        if center is None:
            return self._warn(T("尚未 Enable：沒有安全窗口中心，未送出。"))
        if abs(target - center) > window:
            return self._warn(
                T(
                    "目標 {t} inc 超出安全窗口（中心 {c} ± {n} inc），未送出。目標是絕對位置，可填 {lo} ~ {hi}。",
                    t=target,
                    c=center,
                    n=window,
                    lo=center - window,
                    hi=center + window,
                )
            )
        if not c.enabled:
            return self._warn(T("請先 Enable"))
        if (
            self._beside_minimaster()
            or not self.app.confirm(
                T("CiA 402 Move"),
                T(
                    "移動到 {t} inc？\n{off}\n安全窗口：{lo} ~ {hi} inc。\n請確認軸周圍淨空。",
                    t=target,
                    off=self._offset_text(target),
                    lo=center - window,
                    hi=center + window,
                ),
            )
            or self._beside_minimaster()
        ):
            return
        gen = self.app.stop_gen
        self._busy = True

        def job():
            if self.app.stop_gen != gen:
                raise SafetyError(T("已按停止：CiA 402 沒有移動。"))
            # re-checked here: a re-Enable may have moved the center since the click
            if self.center is None or abs(target - self.center) > window:
                raise SafetyError(T("目標 {t} inc 超出安全窗口，未送出。", t=target))
            c.move_to(target, relative=False, confirm=True)

        def done(result):
            self._busy = False
            if isinstance(result, JobCancelled):
                return
            if isinstance(result, BaseException):
                self._error(T("CiA 402 Move"), result)
            else:
                self.app.note(T("已送出移動到 {t} inc", t=target), theme.OK)

        self.app.worker.submit(self._logged("move", m, f"start target={target} N={window}", job), done, done)

    # stops: ungated SDO writes, no confirmation, not queued
    def do_halt(self):
        self._stop("halt", T("Halt"), lambda c: c.halt())

    def do_quick_stop(self):
        self._stop("quick_stop", T("Quick stop"), lambda c: c.quick_stop())

    def do_disable_voltage(self, m=None):
        self.center = None  # Disable Voltage voids the window; a Move needs a new Enable (Tk thread)
        self._set_center_text()
        self._stop("disable_voltage", T("Disable Voltage"), lambda c: c.disable_voltage(), m)

    def _stop(self, event: str, what: str, send, m=None) -> None:
        """Runs the stop on a daemon thread. The Worker queue would delay it behind a running poll or move, and a
        Tk call here could block for an SDO timeout. stop_gen makes every queued Enable/Move refuse to run.
        The log rows come after the stop frame and outside its try: a log problem is never a failed stop.
        m: an axis other than the current one (the window's close)."""
        m = m or self.app.require_motor()
        if m is None:
            return
        clicked = datetime.now()
        self.app.count_stop(m)
        self._hm_run = None  # a stopped homing run is no longer watched
        c = m.cia402()

        def run():
            try:
                stop_reports.checked_controlword(m, send, c)
            except Exception as exc:
                self._stop_error = (what, exc)  # _tick reports it
                result = f"error: {type(exc).__name__}: {exc}"
            else:
                result = "ok"
            _cia402_log(event, m.node, self.center, detail="start", when=clicked)
            _cia402_log(event, m.node, self.center, detail=result)

        threading.Thread(target=run, name="hmi-cia402-stop", daemon=True).start()
        self.app.note(T("已送出 {what}", what=what), theme.DANGER)


# --------------------------------------------------------------------------- tool windows
class OverviewWindow(tk.Toplevel):
    """多軸總覽: one row per node, read-only. Reads one online node every tick_ms (round robin), so the SDO
    load does not grow with the number of motors; an offline node is retried every retry_s."""

    KEYS = ("Data01", "Data02", "Data08")

    def __init__(self, app):
        super().__init__(app)
        self.app = app
        self.title(T("多軸總覽"))
        self.geometry("1000x320")
        self.configure(background=theme.BG)
        columns = [
            ("node", "Node", 60, False),
            ("fw", T("韌體"), 230, False),
            ("online", T("連線"), 60, False),
            ("d01", T("馬達狀態"), 80, False),
            ("d02", T("報警"), 60, False),
            ("d08", T("電壓 (V)"), 80, False),
            ("emcy", "EMCY", 110, False),
            ("hb", T("心跳"), 150, True),
        ]
        self._ncols = len(columns)
        self.tree = theme.table(self, columns, height=10)
        self.tree.frame.pack(fill="both", expand=True, padx=8, pady=8)
        self.tree.bind("<Double-1>", self._open_axis)
        self.tick_ms = 500
        self._next = 0
        self.protocol("WM_DELETE_WINDOW", self.close)
        self._job = self.after(10, self._tick)

    def close(self):
        if self._job is not None:
            self.after_cancel(self._job)
            self._job = None
        self.app.overview = None
        self.destroy()

    def _row(self, node, motor):
        ident = motor.identity if node in self.app.online else None  # cached once online: no SDO here
        hb, emcy = motor.heartbeat, motor.last_emcy
        values = {
            "node": node,
            "fw": ident.firmware_version if ident else "",
            "online": T("在線") if node in self.app.online else T("離線"),
            "emcy": f"{emcy.error_code:04X}h" if emcy else "",
            "hb": f"{hb.name}  {hb.age:.1f} s" if hb else "",
        }
        iid = str(node)
        if not self.tree.exists(iid):
            self.tree.insert("", "end", iid=iid, values=[""] * self._ncols)
        for key, value in values.items():
            self.tree.set(iid, key, value)

    def _tick(self):
        self._job = self.after(self.tick_ms, self._tick)
        controller = self.app.controller
        if controller is None:
            return
        motors = controller.motors
        for node, motor in motors.items():
            self._row(node, motor)
        if not motors:
            return
        nodes = sorted(motors)
        node = nodes[self._next % len(nodes)]
        motor = motors[node]

        def fill(result):
            if not self.winfo_exists():
                return
            for key, col in zip(self.KEYS, ("d01", "d02", "d08")):
                r = result.get(key)
                value = "" if r is None else r.value / 100 if key == "Data08" else r.value
                self.tree.set(str(node), col, value)

        # liveness (offline on a timeout, online again on an answer) is App.probe, shared with App._watch
        if self.app.probe(node, lambda: motor.read_monitor(keys=self.KEYS), fill):
            self._next += 1

    def _open_axis(self, _event):
        sel = self.tree.selection()
        if sel:
            self.app.open_axis_monitor(int(sel[0]))


class AxisMonitorWindow(tk.Toplevel):
    """單軸監視 or 單軸診斷: the Monitor or Diagnosis page bound to one motor, not the current axis."""

    def __init__(self, app, motor, kind: str = "monitor"):
        super().__init__(app)
        self.app = app
        self.node = motor.node
        self.kind = kind
        self.title(self._title())
        self.geometry("900x560")
        self.configure(background=theme.BG)
        self.page = MonitorPage(self, app) if kind == "monitor" else DiagnosisPage(self, app)
        self.page.pack(fill="both", expand=True)
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.page.on_connected(motor)

    def _title(self) -> str:
        return T("Node {n} 監視", n=self.node) if self.kind == "monitor" else T("Node {n} 診斷", n=self.node)

    def show_online(self, online: bool):
        self.title(self._title() + ("" if online else "  " + T("（離線）")))
        if not online:
            self.page.show_unknown()

    def close(self):
        self.page.on_disconnected()
        self.app.axis_windows.pop(self.node if self.kind == "monitor" else (self.node, self.kind), None)
        self.destroy()


class ToolWindow(theme.ShownToplevel):
    """A hidden window that lives as long as the app; show() raises it, closing only hides it."""

    def __init__(self, app, title, page_cls, geometry):
        super().__init__(app)
        self._title = title
        self.title(title)
        self.geometry(geometry)
        self._size: tuple[int, int] | None = tuple(int(v) for v in geometry.split("x"))
        self.configure(background=theme.BG)
        self.page = page_cls(self, app)
        self.page.pack(fill="both", expand=True)
        self.protocol("WM_DELETE_WINDOW", self._close)
        self.withdraw()

    def show(self):
        if self._size:  # first show: grow to the content (larger fonts or scaling), never past the screen
            self.update_idletasks()
            w = min(max(self._size[0], self.winfo_reqwidth()), self.winfo_screenwidth())
            h = min(max(self._size[1], self.winfo_reqheight()), self.winfo_screenheight() - 60)
            self.geometry(f"{w}x{h}")
            self._size = None
        self.deiconify()
        self.lift()
        theme.keep_content_size(self)

    def _close(self):
        self.withdraw()

    can_only = False  # needs CAN frames: hidden on a UART link

    def on_connected(self, motor):
        self.title(f"{self._title}　Node {motor.node}")
        if self.can_only and not self.master.controller.can_frames:
            self._close()  # not only hidden: a page left visible keeps polling objects a UART link lacks
        self.page.on_connected(motor)

    def on_disconnected(self):
        self.title(self._title)
        self.page.on_disconnected()


class MitWindow(ToolWindow):
    can_only = True

    def __init__(self, app):
        super().__init__(app, T("MIT 控制"), MitPage, "940x520")

    def show(self):
        self.page.visible = True
        super().show()

    def active(self) -> bool:
        return self.page.active()

    def stop_stream(self):
        self.page.stop_stream()

    @property
    def _enabling(self):
        return self.page._enabling

    @_enabling.setter
    def _enabling(self, value):
        self.page._enabling = value

    def _close(self):  # closing the MIT window stops it: no hidden window keeps a motor in motor mode
        if self.page.active() or self.page.can_send():
            self.page.disable()
        self.page.visible = False
        self.withdraw()


class Cia402Window(ToolWindow):
    can_only = True

    def __init__(self, app):
        super().__init__(app, T("CiA 402 控制"), Cia402Page, "1100x620")

    def show(self):
        self.page.visible = True
        super().show()

    def active(self) -> bool:
        return self.page.active()

    def _close(self):  # closing stops it, as MIT does: no hidden window keeps the drive energized
        if self.page.active():
            self.page.do_disable_voltage()
        app = self.page.app  # axes left enabled at an axis switch (level 3), never one Mini-Master enabled
        mm = {n for n, kind in (*app.minimaster.held, *app.minimaster.pending) if kind is RunKind.CIA402}
        for m in app.controller.motors.values() if app.controller else ():
            if m is not self.page.motor and m.node not in mm and m._cia402 is not None and m._cia402.enabled:
                self.page.do_disable_voltage(m)
        self.page.visible = False
        self.withdraw()


class NetIoWindow(ToolWindow):
    def __init__(self, app):
        super().__init__(app, "Net IO", NetIoPage, "520x560")

    def _close(self):  # closing does not turn the inputs off (the emergency stop does not either)
        if self.page.motion_on() and not self.page.app.ask(
            "Net IO",
            T(
                "Net IO 仍開著會讓馬達運轉的輸入，關閉視窗不會停止。\n要停請按「否」，再按「全部取消」。\n仍要關閉視窗？"
            ),
            parent=self,
            icon="warning",
        ):
            return
        self.withdraw()

    def show(self):
        if self.page.app.refuse_beside_minimaster("Net IO"):
            return
        super().show()
        if self.page.motor is not None:
            self.page.refresh()
