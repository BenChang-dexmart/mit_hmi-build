"""Multi-Drive and Multi-Drive Lite tool windows (A_HMI 工具 → Multi-Drive / Multi-Drive Lite, user 2026-11-11).

A_HMI sends one Modbus frame (FC 101 / 65) to many drives. On CAN each drive gets its own RPDO (CANopen v8 §15,
§16.1), through the SDK's MultiDrive object, so every SDK rule applies: prepare() checks the control gate, RAM
01-11 and the RPDO mapping; motion commands need a confirm; JG needs a speed limit; stops bypass every gate;
close() and the emergency stop send FREE to every drive that got a motion command. SubIDs are the connected
nodes only (user 2026-11-11).

On a UART link (user 2026-11-13: A_HMI's UART moved in) the window sends A_HMI's own frame: one Modbus broadcast
(slave 0, FC 65h Multi-Drive / 41h Lite, up to 8 SubID rows), A_HMI's command lists, SubID typed freely, the
reply bytes shown as they came (layout UNKNOWN). Kept from the CAN window, not in A_HMI: the confirm before a
motion command, the JG speed limit, FREE on close and on the emergency stop, 全部 ISTOP."""

import logging
import time
import tkinter as tk
from dataclasses import dataclass
from tkinter import messagebox, ttk

from dexmart import modbus
from dexmart import multidrive as md
from dexmart.errors import ConfigError, SafetyError

from . import theme
from .i18n import T
from .minimaster import Holder
from .worker import JobCancelled, brief, describe

log = logging.getLogger(__name__)

ROWS = 8
ECHO_TIMEOUT = 0.3  # s per drive; the echo carries the state from before the command (bench 2026-10-05)

MD_COMMANDS = (  # (SDK name, A_HMI label), in A_HMI's order
    ("ISTOP", "ISTOP（立即停止）"),
    ("FREE", "FREE（自由停止）"),
    ("SVON", "SVON（伺服開啟）"),
    ("SVOFF", "SVOFF（伺服關閉）"),
    ("ALM_RST", "ALM-RST（警報重置）"),
    ("BRAKE", "BRAKE（剎車）"),
    ("JG", "JG（速度運轉）"),
    ("IMR", "IMR（中斷移動）"),
    ("CS", "CS（設定目前位置）"),
    ("CMR", "CMR（相對移動）"),
    ("CMA", "CMA（絕對移動）"),
    ("NET_IO", "NET-IO"),
    ("SO", "SO（設定原點，OMS1）"),
    ("NULL", "NULL（無動作）"),
)
LITE_COMMANDS = tuple(c for c in MD_COMMANDS if c[0] in md.LITE)
POSITION = {"IMR": "interrupt_move", "CS": "set_position", "CMR": "move_relative", "CMA": "move_absolute"}
POSITION["SO"] = "set_origin"
STOP_CALLS = {"ISTOP": "istop", "FREE": "free", "SVOFF": "svoff", "BRAKE": "brake"}
_LABELS = dict(MD_COMMANDS)
_UART_TEXT = {"JGF": "（CW 運轉）", "JGR": "（CCW 運轉）", "JGS": "（轉換速度）", "JG0": "（減速停止）"}
UART_MD_COMMANDS = tuple(
    (name, _LABELS.get(name, name + _UART_TEXT.get(name, ""))) for name in modbus.UART_MULTI_DRIVE
)
UART_LITE_COMMANDS = tuple((name, _LABELS[name]) for name in modbus.UART_LITE)
UART_SUBIDS = [str(n) for n in range(1, 33)]  # 09-19 (node id) Max 32; any 0..255 can be typed
LITE_ECHO_ALL = 0x7F  # Lite Data2: feedback items bit 0-6 (A_HMI MDL_Echo); the box gives all or none


@dataclass(frozen=True)
class UartRow:
    sub_id: int
    name: str
    cmd: int
    data1: int
    data2: int

    @property
    def motion(self) -> bool:
        return self.name not in modbus.UART_STOPS and self.name != "NULL"


def parse_uart_row(index: int, sub_id: str, name: str, echo: bool, d1: str, d2: str, lite: bool) -> UartRow:
    """One row of A_HMI's UART frame: plain 16-bit values, sent as value & FFFFh (as A_HMI does)."""
    where = f"Driver {index}"
    sid = _int(sub_id, 0, 255, f"{where} SubID")
    table = modbus.UART_LITE if lite else modbus.UART_MULTI_DRIVE
    cmd = table[name] + (0 if lite or echo else modbus.NOECHO)
    if lite:  # A_HMI Lite: Data = Data1; the Echo column fills Data2 with the feedback mask
        return UartRow(sid, name, cmd, _int(d2, -32768, 65535, f"{where} Data"), LITE_ECHO_ALL if echo else 0)
    return UartRow(
        sid, name, cmd, _int(d1, -32768, 65535, f"{where} Data1"), _int(d2, -32768, 65535, f"{where} Data2")
    )


@dataclass(frozen=True)
class Row:
    node: int
    name: str
    echo: bool
    data1: int
    data2: int

    @property
    def motion(self) -> bool:
        return self.name in md.MOTION or self.name == "ALM_RST"


def _int(text: str, lo: int, hi: int, what: str) -> int:
    try:
        value = int(text.strip() or "0")
    except ValueError:
        value = None
    if value is None or not lo <= value <= hi:
        raise ValueError(T("{w} 要是 {lo} ~ {hi} 的整數（目前：「{v}」）", w=what, lo=lo, hi=hi, v=text))
    return value


def parse_row(index: int, node: str, name: str, echo: bool, d1: str, d2: str, lite: bool) -> Row:
    """One table row as A_HMI's notes define it. Raises ValueError naming the row."""
    where = f"Driver {index}"
    if not node.strip():
        raise ValueError(T("{w}：請選 SubID", w=where))
    data1 = 0 if lite else _int(d1, -32768, 32767, f"{where} Data1")
    data2 = _int(d2, -32768, 65535 if name == "NET_IO" else 32767, f"{where} Data{'' if lite else '2'}")
    if name in POSITION:
        if lite:
            raise ValueError(T("{w}：{c} 不是 Multi-Drive Lite 指令", w=where, c=name))
        if data2 > 32767:
            raise ValueError(T("{w} Data2 要是 -32768 ~ 32767 的整數（目前：「{v}」）", w=where, v=d2))
    elif name in ("JG", "NET_IO"):
        if data1:
            raise ValueError(T("{w}：{c} 的 Data1 要是 0", w=where, c=name))
    elif data1 or data2:
        raise ValueError(T("{w}：{c} 的 Data 要是 0", w=where, c=name))
    try:
        md.code(name, echo, lite)  # NoEcho SO / NULL do not fit the 8-bit CMD
    except ConfigError as exc:
        raise ValueError(f"{where}: {exc}") from None
    return Row(int(node), name, echo, data1, data2)


def position_value(row: Row) -> int:
    """Data1 = position high word, Data2 = low word (A_HMI note 4), as one signed 32-bit value."""
    return row.data1 * 65536 + (row.data2 & 0xFFFF)


def _sets_net_io_x(row: Row) -> bool:
    return row.name == "NET_IO" and (row.data2 & 0xFFFF) != 0


class SendFailed(Exception):
    """A row the SDK refused or could not send (the rows before it went out)."""


def send_row(obj, row: Row, stop=None) -> None:
    """One command through the SDK object (prepared by the caller). Motion is already confirmed by the operator."""
    echo = {} if obj.lite else {"echo": row.echo}
    if row.name in STOP_CALLS:
        getattr(obj, STOP_CALLS[row.name])(**echo)
    elif row.name == "NULL":
        obj.null(**echo)
    elif row.name == "ALM_RST":
        obj.alarm_reset(confirm=True, **echo)
    elif row.name == "SVON":
        obj.svon(confirm=True, **echo)
    elif row.name == "JG":
        obj.jog(row.data2, confirm=True, **echo)
    elif row.name == "NET_IO":
        bits = row.data2 & 0xFFFF
        obj.net_io(bits, confirm=True, stop=stop if bits else None, **echo)
    else:
        getattr(obj, POSITION[row.name])(position_value(row), confirm=True, **echo)


class MultiDrivePage(ttk.Frame):
    """Step 1: how many drives; Step 2: SubID, Echo, CMD and Data per drive; 傳送指令 sends them in order."""

    def __init__(self, master, app, lite: bool):
        super().__init__(master, padding=12)
        self.app = app
        self.lite = lite
        self.label = "Multi-Drive Lite" if lite else "Multi-Drive"
        self.motor = None
        self._busy = False
        self._gen = 0  # raised by 全部 ISTOP and by closing the window: a running send stops sending motion
        self._undo = "free"  # the stop a motion command that raced that stop gets afterwards
        self.driven: set[int] = set()  # nodes this window sent motion to since it was last closed (worker)
        self.queued: set[int] = set()
        self.commands = LITE_COMMANDS if lite else MD_COMMANDS
        top = ttk.Frame(self)
        top.pack(fill="x")
        tk.Button(
            top,
            text="■ " + T("緊急停止 (Esc)"),
            command=app.emergency_stop,
            fg=theme.ON_ACCENT,
            bg=theme.STOP_BG,
            activebackground=theme.STOP_BG,
            activeforeground=theme.ON_ACCENT,
            font=("TkHeadingFont", 12),
            padx=12,
            pady=4,
        ).pack(side="right")
        ttk.Button(top, text=T("全部 ISTOP"), command=self.stop_all).pack(side="right", padx=6)
        note = (
            T("Data 是 JG 的轉速（Duty 模式為 0.1 %）或 NET-IO 的位元；其他指令 Data 要是 0。")
            if lite
            else T(
                "JG：Data1 = 0、Data2 = 轉速；IMR／CMR／CMA／CS／SO：Data1 = 位置 High、Data2 = 位置 Low；"
                "NET-IO：Data2 = 位元；其他指令 Data 要是 0。不勾 Echo = 指令碼加 100，驅動器不回傳。"
            )
        )
        ttk.Label(top, text=note, style="Muted.TLabel", wraplength=theme.em(44), justify="left").pack(
            side="left", fill="x", expand=True
        )
        steps = ttk.Frame(self)
        steps.pack(fill="x", pady=(10, 0))
        step1 = ttk.LabelFrame(steps, text=T("Step 1：驅動器數量"), padding=8)
        step1.pack(side="left", fill="y")
        self.count = tk.StringVar(value="1")
        self.count_box = ttk.Combobox(step1, textvariable=self.count, state="readonly", width=4, values=["1"])
        self.count_box.pack(anchor="w")
        self.count_box.bind("<<ComboboxSelected>>", lambda _e: self._enable_rows())
        ttk.Label(step1, text=T("JG 速度上限"), style="Muted.TLabel").pack(anchor="w", pady=(12, 0))
        self.limit = tk.StringVar(value="")
        ttk.Entry(step1, textvariable=self.limit, width=8).pack(anchor="w")
        ttk.Label(
            step1,
            text=T("r/min（Lite Duty：0.1 %）\n沒填不能送 JG"),
            style="Muted.TLabel",
            justify="left",
        ).pack(anchor="w")
        step2 = ttk.LabelFrame(steps, text=T("Step 2：個別驅動器指令"), padding=8)
        step2.pack(side="left", fill="both", expand=True, padx=(10, 0))
        heads = (
            ["", "SubID", "Echo", "CMD", "Data"] if lite else ["", "SubID", "Echo", "CMD", "Data1", "Data2"]
        )
        for c, text in enumerate(heads):
            ttk.Label(step2, text=text).grid(row=0, column=c, sticky="w", padx=3)
        self.rows = []
        labels = [T(label) for _n, label in self.commands]
        for r in range(ROWS):
            node = tk.StringVar(value="")
            echo = tk.BooleanVar(value=True)
            cmd = tk.StringVar(value=labels[0])
            d1, d2 = tk.StringVar(value="0"), tk.StringVar(value="0")
            widgets: list = [ttk.Label(step2, text=f"Driver {r + 1}")]
            widgets.append(ttk.Combobox(step2, textvariable=node, state="readonly", width=5))
            check = ttk.Checkbutton(step2, variable=echo)
            if lite:
                check.state(["disabled"])  # §15.2 lists no NoEcho codes
            widgets.append(check)
            box = ttk.Combobox(step2, textvariable=cmd, values=labels, state="readonly", width=22)
            box.bind("<<ComboboxSelected>>", lambda _e, i=r: self._clear_data(i))
            widgets.append(box)
            if not lite:
                widgets.append(ttk.Entry(step2, textvariable=d1, width=8))
            widgets.append(ttk.Entry(step2, textvariable=d2, width=8))
            for c, w in enumerate(widgets):
                w.grid(row=r + 1, column=c, sticky="w", padx=3, pady=2)
            self.rows.append({"node": node, "echo": echo, "cmd": cmd, "d1": d1, "d2": d2, "widgets": widgets})
        ttk.Button(step2, text=T("傳送指令"), style="Accent.TButton", command=self.send_commands).grid(
            row=ROWS + 1, column=len(heads) - 1, sticky="e", pady=(8, 0)
        )
        logs = ttk.Frame(self)
        logs.pack(fill="both", expand=True, pady=(10, 0))
        self.sent = self._log_box(logs, T("傳送（Sent Data）"))
        self.received = self._log_box(logs, T("接收（Received Data）"))
        self._enable_rows()

    def _log_box(self, parent, title):
        frame = ttk.LabelFrame(parent, text=title, padding=4)
        frame.pack(side="left", fill="both", expand=True, padx=(0, 6))
        text = tk.Text(frame, height=8, width=40, state="disabled", font="TkFixedFont")
        text.pack(fill="both", expand=True)
        ttk.Button(frame, text=T("清除"), command=lambda: self._clear(text)).pack(anchor="e", pady=(4, 0))
        return text

    @staticmethod
    def _clear(text):
        text.configure(state="normal")
        text.delete("1.0", "end")
        text.configure(state="disabled")

    def _append(self, text, line: str):
        """One line in the Sent or Received box, and in the log file: what went out and what came back."""
        log.info("%s %s: %s", self.label, "sent" if text is self.sent else "received", line)
        text.configure(state="normal")
        text.insert("end", line + "\n")
        text.see("end")
        text.configure(state="disabled")

    # ---------------------------------------------------------------- connection
    def nodes(self) -> list[int]:
        controller = self.app.controller
        return sorted(n for n in (controller.motors if controller else {}) if n in self.app.online)

    @property
    def uart(self) -> bool:
        controller = self.app.controller
        return controller is not None and not controller.can_frames

    def _set_commands(self, commands) -> None:
        if commands is self.commands:
            return
        self.commands = commands
        labels = [T(label) for _n, label in commands]
        for row in self.rows:
            row["widgets"][3].configure(values=labels)
            row["cmd"].set(labels[0])

    def on_connected(self, motor):
        self.motor = motor
        if self.uart:
            self._set_commands(UART_LITE_COMMANDS if self.lite else UART_MD_COMMANDS)
            self.count_box.configure(values=[str(i) for i in range(1, ROWS + 1)])
            for i, row in enumerate(self.rows):
                row["widgets"][1].configure(values=UART_SUBIDS, state="normal")
                if not row["node"].get():
                    row["node"].set(str(motor.node) if i == 0 else "")
            self._enable_rows()
            return
        self._set_commands(LITE_COMMANDS if self.lite else MD_COMMANDS)
        for row in self.rows:
            row["widgets"][1].configure(state="readonly")
        nodes = [str(n) for n in self.nodes()]
        self.count_box.configure(values=[str(i) for i in range(1, min(ROWS, len(nodes)) + 1)] or ["1"])
        for i, row in enumerate(self.rows):
            row["widgets"][1].configure(values=nodes)
            if row["node"].get() not in nodes:
                row["node"].set(nodes[i] if i < len(nodes) else "")
        if int(self.count.get()) > len(nodes):
            self.count.set(str(max(1, len(nodes))))
        self._enable_rows()

    def on_disconnected(self):
        self.motor = None

    def _enable_rows(self):
        n = int(self.count.get())
        for i, row in enumerate(self.rows):
            for w in row["widgets"][1:]:
                if self.lite and w is row["widgets"][2] and not self.uart:  # CAN Lite has no NoEcho codes
                    continue
                w.state(["!disabled"] if i < n else ["disabled"])

    # ---------------------------------------------------------------- commands
    def _command(self, label: str) -> str:
        return next(name for name, text in self.commands if T(text) == label)

    def parsed_rows(self) -> list[Row]:
        out = []
        for i, row in enumerate(self.rows[: int(self.count.get())]):
            out.append(
                parse_row(
                    i + 1,
                    row["node"].get(),
                    self._command(row["cmd"].get()),
                    self.lite or row["echo"].get(),
                    row["d1"].get(),
                    row["d2"].get(),
                    self.lite,
                )
            )
        nodes = [r.node for r in out]
        if len(set(nodes)) != len(nodes):
            raise ValueError(T("同一個 SubID 選了兩次"))
        return out

    def _object(self, motor):
        return motor.multidrive_lite() if self.lite else motor.multidrive()

    def send_commands(self):
        if self.app.controller is None:
            messagebox.showwarning(T("未連線"), T("請先連線"), parent=self)
            return
        if self._busy:
            return
        if self.uart:
            self._send_uart()
            return
        title = self.label
        try:
            rows = self.parsed_rows()
            limit = None
            if any(r.name == "JG" for r in rows) or self.limit.get().strip():
                limit = _int(self.limit.get(), 1, 32767, T("JG 速度上限"))
            for r in rows:  # checked again by the SDK; here so no drive gets a command before a refusal
                if r.name == "JG" and abs(r.data2) > limit:
                    raise ValueError(T("Node {n}：JG {v} 超過速度上限 {m}", n=r.node, v=r.data2, m=limit))
        except ValueError as exc:
            self._refused(str(exc))
            return
        motion = [r for r in rows if r.motion]
        for r in rows:
            if _sets_net_io_x(r) and self.app.net_io_stopping(r.node):
                self._refused(self.app.net_io_stopped_text(r.node))
                return
        # one drive takes motion from one window: the other command set goes to another RPDO of the same drive
        busy = self._other_driven()
        for r in motion:
            if r.node in busy:
                self._refused(self._other_text(r.node))
                return
            if self.app.control_holder(self.app.controller.motors[r.node]) is Holder.MIT:
                self._refused(T("Node {n} 由 {w} 控制中，請先停止。", n=r.node, w=Holder.MIT.value))
                return
        gen, own = self.app.stop_gen, self._gen
        counts = {r.node: self.app.net_io_stop_count(r.node) for r in rows}
        controller = self.app.controller
        if motion:
            lines = "\n".join(
                f"Node {r.node}：{r.name}  {r.data1}  {r.data2}"
                + (T("（位置 {p}）", p=position_value(r)) if r.name in POSITION else "")
                for r in motion
            )
            motors = self.app.controller.motors
            if not self.app.confirm(
                title,
                T("以下指令可能讓馬達運轉：\n{l}\n\n請確認軸周圍淨空。", l=lines),
                motors[motion[0].node],
                name=False,  # the rows name their own nodes
            ):
                return
            if self.app.stop_gen != gen or self._gen != own or self.app.controller is not controller:
                log.info("%s send cancelled by a stop during the confirm", self.label)
                return
        lite = self.lite
        self._busy = True
        self.queued = {r.node for r in motion}

        def stopped():
            return self.app.stop_gen != gen or self._gen != own

        def net_io_stopped(node: int) -> bool:
            return self.app.net_io_stopped_since(node, gen, counts[node]) or self._gen != own

        def job():
            objs = {}
            for r in rows:  # prepare every drive first: a refusal sends nothing
                obj = self._object(controller.motors[r.node])
                if not obj.prepared:
                    obj.prepare()
                if limit is not None:
                    obj.set_speed_limit(limit)
                objs[r.node] = obj
            out: dict[int, object] = {}
            sent = []
            for i, r in enumerate(rows):
                if stopped() and r.motion:  # a stop landed: no more motion from this send
                    out[i] = JobCancelled(T("已按停止，未送出"))
                    continue
                obj, m = objs[r.node], controller.motors[r.node]
                before = m.tpdo(obj.rpdo)
                try:
                    if r.motion and r.node in self._other_driven():  # checked again on the worker queue
                        raise SafetyError(self._other_text(r.node))
                    send_row(obj, r, lambda n=r.node: net_io_stopped(n))
                    if r.motion:
                        self.driven.add(r.node)
                except Exception as exc:  # refused or failed: report what went out, send nothing after it
                    out[i] = SendFailed(brief(exc))
                    out.update((j, JobCancelled(T("前一列失敗，未送出"))) for j in range(i + 1, len(rows)))
                    break
                finally:
                    if r.motion and stopped():  # the stop may have gone out before this command: stop again
                        getattr(obj, "istop" if self._undo == "istop" else "free")()
                        if self._gen != own and self._undo == "free":  # the window closed: it drives nothing
                            self.driven.discard(r.node)
                sent.append((i, r, obj, before))
            # every command is out before the first wait, so the drives start together: without an echo (Lite
            # with TPDO4 on SYNC) each row used to wait 0.3 s before the next went out (bench 2026-11-12)
            deadline = time.monotonic() + ECHO_TIMEOUT
            for i, r, obj, before in sent:
                echo = None
                if r.echo:
                    try:
                        left = max(0.01, deadline - time.monotonic())
                        echo = obj.wait_echo(left, before.seq if before else 0)
                    except Exception as exc:  # no echo: the drive may be pre-operational or 09-27 differs
                        echo = exc
                out[i] = echo
            return [(r, out[i]) for i, r in enumerate(rows)]

        def done(result):
            self._busy = False
            self.queued = set()
            if isinstance(result, JobCancelled):
                self.app.note(str(result) or T("已按停止"), theme.DANGER)
                return
            if isinstance(result, BaseException):
                self._refused(describe(result))
                return
            for r, echo in result:
                data = f"{r.data2}" if lite else f"{r.data1} {r.data2}"
                if isinstance(echo, JobCancelled):
                    self._append(self.sent, f"Node {r.node}  {r.name}  {echo}")
                    continue
                if isinstance(echo, SendFailed):
                    self._append(self.sent, f"Node {r.node}  {r.name}  " + T("未送出：{e}", e=echo.args[0]))
                    self._refused(f"Node {r.node} {r.name}: {echo.args[0]}")
                    continue
                self._append(self.sent, f"Node {r.node}  {r.name}{'' if r.echo else '（NoEcho）'}  {data}")
                if echo is None:
                    continue
                if isinstance(echo, BaseException):
                    self._append(self.received, f"Node {r.node}  " + T("無回應：{e}", e=echo))
                else:
                    values = echo.values or {}
                    shown = "  ".join(f"{i:04X}h.{s:02X}={v}" for (i, s), v in values.items()) or echo.raw
                    self._append(self.received, f"Node {r.node}  {shown}")

        self.app.worker.submit(job, done, done)

    # ---------------------------------------------------------------- UART (A_HMI's broadcast frame)
    def _uart_rows(self) -> list[UartRow]:
        out = [
            parse_uart_row(
                i + 1,
                row["node"].get(),
                self._command(row["cmd"].get()),
                row["echo"].get(),
                row["d1"].get(),
                row["d2"].get(),
                self.lite,
            )
            for i, row in enumerate(self.rows[: int(self.count.get())])
        ]
        ids = [r.sub_id for r in out]
        if len(set(ids)) != len(ids):
            raise ValueError(T("同一個 SubID 選了兩次"))
        return out

    def _uart_frame(self, rows, transport) -> bytes:
        body = modbus.multidrive_body([(r.sub_id, r.cmd, r.data1, r.data2) for r in rows], self.lite)
        return modbus.encode(body, transport.ascii)

    def _send_uart(self):
        title = self.label
        try:
            rows = self._uart_rows()
            jogs = [r for r in rows if r.name == "JG"]
            if jogs or self.limit.get().strip():
                limit = _int(self.limit.get(), 1, 32767, T("JG 速度上限"))
                for r in jogs:
                    speed = r.data1 if self.lite else r.data2
                    speed = speed - 0x10000 if speed > 32767 else speed
                    if abs(speed) > limit:
                        raise ValueError(T("Node {n}：JG {v} 超過速度上限 {m}", n=r.sub_id, v=speed, m=limit))
            transport = self.app.controller.transport
            frame = self._uart_frame(rows, transport)
        except ValueError as exc:
            self._refused(str(exc))
            return
        motion = [r for r in rows if r.motion]
        busy = self._other_driven()
        for r in motion:
            if r.sub_id in busy:
                self._refused(self._other_text(r.sub_id))
                return
        if motion:
            lines = "\n".join(f"SubID {r.sub_id}：{r.name}  {r.data1}  {r.data2}" for r in motion)
            if not self.app.confirm(
                title,
                T("以下指令可能讓馬達運轉：\n{l}\n\n請確認軸周圍淨空。", l=lines),
                self.motor,
                name=False,
            ):
                return
        gen, own = self.app.stop_gen, self._gen
        motor = self.motor
        ids = {r.sub_id for r in motion}
        self._busy = True
        self.queued = set(ids)

        def stopped():
            return self.app.stop_gen != gen or self._gen != own

        def job():
            if motion and stopped():
                raise JobCancelled(T("已按停止，未送出"))
            if motion:  # the control gate of MultiDrive.prepare() on CAN; it knows the connected drive only
                motor._require_control()
            for sid in ids & self._other_driven():  # checked again on the worker queue
                raise SafetyError(self._other_text(sid))
            self.driven.update(ids)  # before the send: a stop that runs after this covers them
            try:
                return transport.send_raw(frame), []
            finally:
                if motion and stopped():  # the stop may have gone out before this frame: stop again
                    undo = self._undo
                    errors = self._uart_stop("ISTOP" if undo == "istop" else "FREE", ids, transport)
                    if undo == "free" and not errors:
                        self.driven -= ids
                    if errors:
                        raise SendFailed(T("停止沒有送出：{e}", e="; ".join(errors)))

        def done(result):
            self._busy = False
            self.queued = set()
            if isinstance(result, JobCancelled):
                self.app.note(str(result) or T("已按停止"), theme.DANGER)
                return
            if isinstance(result, SendFailed):
                log.error("%s: %s", self.label, result.args[0])
                messagebox.showerror(
                    self.label, T("請立即切斷馬達電源！") + "\n" + result.args[0], parent=self
                )
                return
            if isinstance(result, BaseException):
                self._refused(describe(result))
                return
            result = result[0]
            self._append(self.sent, " ".join(f"{b:02X}" for b in frame))
            for r in rows:
                self._append(self.sent, f"  SubID {r.sub_id}  {r.name}  {r.data1}  {r.data2}")
            self._append(self.received, " ".join(f"{b:02X}" for b in result) if result else T("無回應"))

        self.app.worker.submit(job, done, done)

    def _uart_stop(self, name: str, sub_ids, transport=None) -> list[str]:
        """`name` to every SubID, now, on the calling thread, 8 rows per broadcast; the error of each frame
        that did not go out (empty when all did). No Tk calls: the worker uses it too (with the transport its
        job took: app.controller is None once a disconnect has started); the log records it."""
        ids = sorted(set(sub_ids))
        if transport is None:
            controller = self.app.controller
            if controller is None:
                return [f"SubID {', '.join(map(str, ids))}: " + T("未連線")] if ids else []
            transport = controller.transport
        table = modbus.UART_LITE if self.lite else modbus.UART_MULTI_DRIVE
        errors = []
        for at in range(0, len(ids), modbus.MULTI_DRIVE_MAX):
            batch = ids[at : at + modbus.MULTI_DRIVE_MAX]
            try:
                frame = self._uart_frame([UartRow(i, name, table[name], 0, 0) for i in batch], transport)
                transport.send_raw(frame, listen=0.02)
                log.info("%s sent: %s SubID %s", self.label, name, batch)
            except Exception as exc:  # the caller shows it: a stop that did not go out must be seen
                log.error("%s: %s to SubID %s not sent: %s", self.label, name, batch, exc)
                errors.append(f"SubID {', '.join(map(str, batch))}: {brief(exc)}")
        return errors

    def _clear_data(self, index: int) -> None:
        """A command picked from the list: Data the new command must have at 0 goes back to 0, so a value
        left from a JG does not get a FREE refused (bench 2026-11-12)."""
        row = self.rows[index]
        name = next(n for n, label in self.commands if T(label) == row["cmd"].get())
        if self.uart:
            return  # A_HMI keeps the Data as typed
        if name not in POSITION:
            row["d1"].set("0")
            if name not in ("JG", "NET_IO"):
                row["d2"].set("0")

    def _refused(self, text: str) -> None:
        """A refusal or failure: in the log first (the bench record), then the dialog."""
        log.warning("%s refused: %s", self.label, text)
        self.app.error(self.label, text, parent=self)

    def stop_all(self):
        """ISTOP right away, on the Tk thread (best-effort frames, no queue), to every connected drive this
        command set has an RPDO for, whatever the rows show now. A running send stops sending motion."""
        self._undo, self._gen = "istop", self._gen + 1
        if self.uart:
            ids = self.driven | {int(r["node"].get()) for r in self.rows if r["node"].get().strip().isdigit()}
            ids = {i for i in ids if 0 <= i <= 0xFF}
            errors = self._uart_stop("ISTOP", ids)
            if errors:
                self._refused(T("ISTOP 沒有送出：{e}", e="; ".join(errors)))
            elif ids:
                self._append(self.sent, "ISTOP  SubID " + ", ".join(map(str, sorted(ids))))
            return
        for node, obj in self._stop_targets(lambda o: o.rpdo is not None):
            try:
                obj.istop()
                self._append(self.sent, f"Node {node}  ISTOP")
            except Exception as exc:  # one failure never skips another drive
                self._append(self.sent, f"Node {node}  ISTOP  " + T("失敗：{e}", e=brief(exc)))

    def _stop_targets(self, keep):
        controller = self.app.controller
        if controller is None:
            return []
        return [(n, o) for n, m in controller.motors.items() if keep(o := self._object(m))]

    def active(self) -> bool:
        controller = self.app.controller
        if controller is None:
            return False
        if not controller.can_frames:
            return bool(self.driven)
        return any(self._object(m).motion_sent for m in controller.motors.values())

    def _other_driven(self) -> set[int]:
        """Nodes the other Multi-Drive window drives: one drive takes motion from one window, since the other
        command set goes to another RPDO of the same drive."""
        other = getattr(self.app, "md_window" if self.lite else "md_lite_window", None)
        return set(other.page.driven) if other is not None else set()

    def _other_text(self, node: int) -> str:
        return T("Node {n} 已由另一個 Multi-Drive 視窗送過運轉指令：請先關閉那個視窗（會送 FREE）。", n=node)

    def close_stop(self):
        """FREE to every drive that got a motion command from this command set (window closed); a running send
        stops sending motion and frees what it sends after this."""
        self._undo, self._gen = "free", self._gen + 1
        driven, self.driven = set(self.driven), set()
        failed = []
        if self.app.controller is not None and not self.app.controller.can_frames:
            errors = self._uart_stop("FREE", driven)
            if errors:
                self.driven |= driven  # not freed: still driven, so Esc and disconnect try again
                failed += errors
        for _node, obj in self._stop_targets(lambda o: o.motion_sent and o.rpdo is not None):
            try:
                obj.free()
                log.info("%s close: FREE to node %d", self.label, _node)
            except Exception as exc:  # one failure never skips another drive
                log.exception("Multi-Drive FREE on close failed")
                failed.append(f"Node {_node}: {exc}")
        if failed:  # closing the window is taken as "stopped": a FREE that did not go out must be seen
            messagebox.showerror(
                self.label,
                T(
                    "關閉視窗時 FREE 沒有送出，馬達可能仍在運轉：請立即切斷馬達電源！\n（{e}）",
                    e="; ".join(failed),
                ),
            )


class MultiDriveWindow(theme.ShownToplevel):
    """Hidden until opened; closing sends FREE to drives that got a motion command (as MIT closing sends FD)."""

    def __init__(self, app, lite: bool):
        super().__init__(app)
        self.title("Multi-Drive Lite" if lite else "Multi-Drive")
        self.configure(background=theme.BG)
        self.page = MultiDrivePage(self, app, lite)
        self.page.pack(fill="both", expand=True)
        self.protocol("WM_DELETE_WINDOW", self._close)
        self.withdraw()

    def show(self):
        app = self.page.app
        if app.refuse_beside_minimaster(
            self.title(), app.controller.motors.values() if app.controller else ()
        ):
            return
        self.deiconify()
        self.lift()
        theme.keep_content_size(self)

    def _close(self):
        try:
            self.page.close_stop()
        finally:
            self.withdraw()

    def on_connected(self, motor):
        self.page.on_connected(motor)

    def on_disconnected(self):
        self.page.on_disconnected()
