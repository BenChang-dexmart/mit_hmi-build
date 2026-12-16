import re
import tkinter as tk
from tkinter import ttk

from dexmart.errors import (
    ConfigError,
    SafetyError,
)

from . import log, theme
from .i18n import T
from .page_base import ToolPage
from .worker import JobCancelled

# --------------------------------------------------------------------------- Net IO
_ENUM_ITEM = re.compile(r"(\d+)\s*=\s*([^,]+?)\s*(?:,|\.?$)")
# 09-01..15 functions that can make the motor turn (mdi2 09-01 text): shown in red
_MOTION_FUNCTIONS = {1, 2, 14, 27}  # S/S/FWD, CCW/CW/REV, SERVO-ON, HOME


def _net_io_params(m):
    """RAM 09-01..09-15 and 09-16, or None when the parameter file lacks them (functions UNKNOWN)."""
    pids = [f"09-{i:02d}" for i in range(1, 17)]
    if not m.catalog or any(pid not in m.catalog for pid in pids):
        return None
    raws = tuple(m.read_raw(pid, "ram") for pid in pids)
    return raws[:15], raws[15]


def _enum_from_text(text: str) -> dict[int, str]:
    """'0=NC, 1=S/S(SC)/FWD(CC), ...' (DRIVERLIST description) -> {0: 'NC', 1: 'S/S(SC)/FWD(CC)', ...}."""
    return {int(k): v.strip() for k, v in _ENUM_ITEM.findall(text)}


def _check_motion_fault(m):
    # Data02 can retain an old alarm after recovery. Data01 is the current state.
    values = m.read_monitor(keys=("Data01", "Data02"))
    if "Data01" not in values:
        raise SafetyError(T("無法確認馬達狀態，未送出 Net IO。"))
    if values["Data01"].raw == 5:
        alarm = values.get("Data02")
        code = alarm.raw if alarm else "?"
        if code == 23 and m.identity.firmware_version.startswith("OMS2MD1"):
            raise SafetyError(T("Node {n} 警報 23（MIT 位置超限保護），未送出 Net IO。", n=m.node))
        raise SafetyError(T("Node {n} 故障（警報 {code}），未送出 Net IO。", n=m.node, code=code))


class NetIoPage(ToolPage):
    """Net IO (CANopen v8: 3014h Net-IO Xin RW). Bit n is remote input Xn, whose function is parameter
    09-(n+1); 0 = NC (no function). Only assigned inputs are shown, as plain check boxes (user 2026-10-07)."""

    def __init__(self, master, app):
        super().__init__(master, app)
        self.header = ttk.Label(self, text="Net IO", font=("TkHeadingFont", 12))
        self.header.pack(anchor="w")
        ttk.Label(
            self,
            text=T("紅字功能會讓馬達運轉；黃色＝尚未送出。"),
            style="Muted.TLabel",
            wraplength=theme.em(37),
        ).pack(anchor="w", pady=(2, 8))
        self.box = ttk.Frame(self)
        self.box.pack(fill="both", expand=True)
        self.note = ttk.Label(self, text="", style="Muted.TLabel", wraplength=theme.em(37))
        self.note.pack(anchor="w", pady=(6, 0))
        bar = ttk.Frame(self)
        bar.pack(fill="x", pady=(10, 0))
        ttk.Button(bar, text=T("送出訊號"), style="Accent.TButton", command=self.write).pack(side="left")
        ttk.Button(bar, text=T("全部取消"), command=self.all_off).pack(side="left", padx=6)
        ttk.Button(bar, text=T("重新讀取"), command=self.refresh).pack(side="left")
        self.instant = tk.BooleanVar(value=True)
        ttk.Checkbutton(bar, text=T("立即傳送"), variable=self.instant).pack(side="left", padx=6)
        self.x_vars = [tk.BooleanVar() for _ in range(15)]  # X0..X14: 09-01..09-15 (X15 has no function)
        self.functions = [tk.StringVar(value="") for _ in range(15)]
        self.visible_bits: list[int] = []
        self._rows: dict[int, tuple] = {}
        self.motion_bits: set[int] = set()
        self._drive_x = 0
        self._sending = 0  # sends queued or on the wire: what X will be is not known until they end
        self._read_node = None
        self._snapshot = None  # (09-01..15, 09-16) as read; a send re-reads them and aborts on any change
        self._blocked = ""  # why sending is refused for the axis that was read
        # axes the page left with a run input on (axis switch at access level 3): motor -> this session wrote X
        self._left_on: dict = {}

    def on_connected(self, motor):
        super().on_connected(motor)
        self._clear()
        if self.winfo_toplevel().state() == "normal":  # open window: show the new axis right away
            self.refresh()

    def on_disconnected(self):
        if self.motor is not None and self._run_input_on():
            self._left_on[self.motor] = self.motor.net_io_on
        super().on_disconnected()
        self._clear()

    def _clear(self):
        self._read_node = None  # write() needs a read of the current axis first
        self._drive_x = 0
        self._snapshot = None
        self._blocked = ""
        self.motion_bits = set()
        self.header.configure(text="Net IO")
        for var in self.x_vars:
            var.set(False)
        for var in self.functions:
            var.set("")
        self._show_rows([], 0)

    def _run_input_on(self) -> bool:
        return any(self._drive_x >> b & 1 for b in self.motion_bits)

    def left_on(self) -> list:
        """The connected motors the page left with a run input on. One ends at a read of that motor; an X this
        session wrote also at its acknowledged X = 0 (Motor.net_io_on)."""
        live = self.app.controller.motors if self.app.controller is not None else {}
        return [m for m, ours in self._left_on.items() if live.get(m.node) is m and (m.net_io_on or not ours)]

    def motion_on(self) -> bool:
        """True while the drive's last read X has an input on whose function runs the motor, on this axis or
        one the page left, and while a send is on its way (the axis, the language and the driver file stay as
        they are until it ends)."""
        return bool(self._sending) or self._run_input_on() or bool(self.left_on())

    def sending_to(self, m) -> bool:
        """A send of this window to motor m is queued or on the wire: it controls m until the send ends."""
        return bool(self._sending) and self.motor is m

    def pending_bits(self) -> set[int]:
        """Inputs ticked differently from the drive's last read value (not sent yet)."""
        return {b for b, v in enumerate(self.x_vars) if v.get() != bool(self._drive_x >> b & 1)}

    def _toggle(self, bit: int):
        self.x_vars[bit].set(not self.x_vars[bit].get())
        self._clicked()

    def _clicked(self):
        self._mark()
        if self.instant.get():
            self.write()

    def _show_rows(self, bits: list[int], unassigned: int, note: str = ""):
        """One check box per assigned input; NC inputs are only counted in the note."""
        if bits != self.visible_bits:
            self._build_rows(bits)
        for bit, (_, _, _, label) in self._rows.items():
            colour = theme.DANGER if bit in self.motion_bits else theme.TEXT
            if str(label.cget("fg")) != colour:
                label.configure(fg=colour)
        if unassigned and not note:
            note = T("其餘 {n} 個輸入未指定功能（參數 09-01～09-15 設為 0 = NC），勾選無作用。", n=unassigned)
        self.note.configure(text=note)
        self._mark()

    def _build_rows(self, bits):
        for child in self.box.winfo_children():
            child.destroy()
        self._rows = {}
        self.visible_bits = bits
        for bit in bits:
            row = tk.Frame(self.box, bg=theme.BG)
            row.pack(fill="x", pady=1)
            box = tk.Checkbutton(
                row, variable=self.x_vars[bit], command=self._clicked, bg=theme.BG, highlightthickness=0
            )
            box.pack(side="left")
            num = tk.Label(row, text=f"X{bit}", width=4, anchor="w", bg=theme.BG)
            num.pack(side="left")
            num.bind("<Button-1>", lambda _e, b=bit: self._toggle(b))
            label = tk.Label(row, textvariable=self.functions[bit], anchor="w", bg=theme.BG)
            label.pack(side="left", fill="x", expand=True)
            label.bind("<Button-1>", lambda _e, b=bit: self._toggle(b))
            self._rows[bit] = (row, box, num, label)

    def _mark(self):
        pending = self.pending_bits() if self._read_node is not None else set()
        for bit, widgets in self._rows.items():
            bg = theme.PENDING_BG if bit in pending else theme.BG
            if str(widgets[0].cget("bg")) == bg:
                continue
            for widget in widgets:
                widget.configure(bg=bg)

    def refresh(self, m=None):
        m = m or self.app.require_motor()
        if m is None:
            return
        gen, count, stopping = self.app.stop_gen, self.app.net_io_stop_count(m.node), self.app.stopping()

        def read():
            x, _y = m.read_net_io()
            snapshot = _net_io_params(m)
            funcs = {}
            if snapshot is not None:
                for i, raw in enumerate(snapshot[0]):
                    names = _enum_from_text(m.catalog[f"09-{i + 1:02d}"].description)
                    funcs[i] = (raw, names.get(raw, f"{raw}（?）"), raw in names)
            refused = snapshot is not None and bool(m.net_io_stop_refusal(snapshot[1]))
            return x, funcs, snapshot, refused, m.net_io_logic_row

        def done(result):
            if self.motor is not m:
                return  # the axis changed while this read was queued
            x, funcs, snapshot, refused, logic_row = result
            self._left_on.pop(m, None)
            self._read_node = m.node
            self._drive_x = x
            self._snapshot = snapshot
            self.header.configure(text=T("Node {n} 的 Net IO", n=m.node))
            # unknown codes count as able to move the motor: the text skips some numbers
            self.motion_bits = {
                b for b, (raw, _n, known) in funcs.items() if raw in _MOTION_FUNCTIONS or not known
            }
            keep_ticks = self._sending or stopping or bool(self._stopped_since(m.node, gen, count))
            for bit in range(15):
                if not keep_ticks:
                    self.x_vars[bit].set(bool(x >> bit & 1))
                self.functions[bit].set(funcs[bit][1] if bit in funcs else "")
            assigned = [b for b in range(15) if b in funcs and funcs[b][0] != 0]
            note = ""
            if snapshot is None:
                self._blocked = note = T("無法讀取輸入功能（沒有對應的參數檔），不能送出。")
            elif refused:
                self._blocked = note = (
                    T("參數 09-16 不是 0（反向邏輯：不勾＝開啟），本視窗不支援，不能送出。")
                    if logic_row
                    else T("參數檔的 09-16 不是 Net IO 作動邏輯，停止時無法確定能關閉輸入，不能送出。")
                )
            else:
                self._blocked = ""
            self._show_rows(assigned if snapshot is not None else [], 15 - len(assigned), note)

        self.app.run(read, done, "Net IO")

    def _writable(self):
        m = self.app.require_motor()
        if m is None:
            return None
        if reason := self._unwritable(m):
            self.app.warn(T("寫入 Net IO X"), reason)
            return None
        return m

    def _unwritable(self, m) -> str:
        if self._read_node != m.node:
            return T("請先讀取 Node {n} 的 Net IO。", n=m.node)
        return self._blocked

    def _stopped_since(self, node: int, gen: int, count: int) -> str:
        if self.app.net_io_stopped_since(node, gen, count):
            return self.app.net_io_stopped_text(node)
        return ""

    def _send(self, m, x: int):
        """Write X only if 09-01..16 still match what the window shows (no stale labels)."""
        snapshot, gen, count = self._snapshot, self.app.stop_gen, self.app.net_io_stop_count(m.node)
        if x and (reason := self._stopped_since(m.node, gen, count)):
            self.app.warn(T("寫入 Net IO X"), reason)
            return

        motion = any(x >> bit & 1 for bit in self.motion_bits)
        stopped = ""

        def stop() -> bool:
            nonlocal stopped
            stopped = self._stopped_since(m.node, gen, count)
            return bool(stopped)

        def send():
            if x and stop():
                raise SafetyError(stopped)
            if _net_io_params(m) != snapshot:  # also for 0: under inverted 09-16 logic 0 switches inputs on
                raise ConfigError(
                    T(
                        "Node {n} 的輸入功能（09-01～09-16）在讀取後被改過，沒有送出；請按「重新讀取」。",
                        n=m.node,
                    )
                )
            if motion:
                if stop():
                    raise SafetyError(stopped)
                _check_motion_fault(m)
            log.info("net io write", node=m.node, x=f"{x:04X}h")
            try:
                m.write_net_io(x, confirm=True, stop=stop if x else None)
            except SafetyError as exc:
                if stopped:
                    raise SafetyError(stopped) from exc
                raise

        def ended(result):
            self._sending -= 1
            if isinstance(result, BaseException) and (
                stopped or self.app.stop_gen != gen or self.app.net_io_stop_count(m.node) != count
            ):
                self.clear_ticks()
            if not isinstance(result, JobCancelled) and self.motor is m:
                self.refresh(m)

        self._sending += 1
        self.app.run(send, ended, T("寫入 Net IO"), keep=not x, on_error=ended)

    def write(self):
        m = self._writable()
        if m is None:
            return
        x = sum(1 << b for b in self.visible_bits if self.x_vars[b].get())  # unassigned inputs go out as 0
        self._send(m, x)

    def all_off(self):
        m = self.app.require_motor()
        if m is None:
            return
        if left := self.left_on():  # 全部取消 is the stop the close confirm names: it reaches those axes too
            self._left_on = dict.fromkeys(left, True)  # from here Motor.net_io_on says when each is cleared
            log.info("net io all off", left=[n.node for n in left])
            self.app.stop_net_io(left)
        if reason := self._unwritable(m):
            self.app.stop_written_net_io([m])
            self.app.note(f"{T('寫入 Net IO X')}：{reason}", theme.DANGER)
            return
        self.clear_ticks()
        log.info("net io all off", node=m.node)
        self.app.stop_net_io([m])

    def clear_ticks(self):
        for var in self.x_vars:
            var.set(False)
        self._mark()
