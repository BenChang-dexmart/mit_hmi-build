"""Mini-Master (A_HMI 工具 → Mini-Master, 迷你上控): on CAN, a bus monitor that sends frames typed in cansend
form (603#4000100000000000). Every frame on the bus is shown (Session.tap); the capture is saved in candump -l
form and goes into the diagnostics zip.

At every access level (`plan`): an SDO upload request (600h+node, command 40h) and the stops the SDK already
sends (MIT FD to a connected node, Multi-Drive / Lite FREE and ISTOP to a drive whose RPDO prepare() found).

At access level 3, also frames that can make a motor run (`plan_motion`). Each is decoded into the SDK call that
sends the same frame (MIT enable / send_mit / set_zero, write_raw, write_net_io, the Cia402 and MultiDrive
methods, Controller.nmt / send_sync), never sent as raw bytes: the SDK's ranges, caps, watchdog, unknown-result write
block and stop registration apply, so 急停, Esc, disconnect and close stop what Mini-Master started through
Controller.run_stops (FD for MIT). A frame with no such call, or for a node that is not connected, is refused.
One confirm per frame or per command list; refused while MIT streams on any axis or another window controls
the node.

On a UART link (user 2026-11-13: A_HMI's UART moved in) it is A_HMI's Mini-Master: hex bytes typed with spaces,
the CRC (RTU) or ':' LRC CR LF (ASCII) added when 加檢查碼 is on, sent and received bytes shown in decimal
(or the reply as characters). A read (FC3) and a Multi-Drive / Lite broadcast whose every row is a stop are
sent at every level; at level 3 also a broadcast with motion rows to connected SubIDs (FREE to them on 急停,
disconnect and close). Writes (FC6) stay refused.

Command list (A_HMI's .CL file, Mini_Master.h): `CMD <frame as typed>` and `DELAY <ms>` lines, run in order,
again from the top with 循環. Opening a file only shows it (`ListState`, A_HMI Browse);
開始執行 checks every CMD against the rules above and confirms before the first one goes out, also when it
resumes. 停止執行 pauses the list without sending anything (A_HMI Pause); 開始執行 then continues after the last
line that went out. A failing line pauses the list at that line; Esc, 急停 and disconnect stop the drives and put
the list back to line 1; closing the window or switching the axis only puts the list back to line 1 and stops
nothing (A_HMI checks nothing and never stops)."""

import collections
import re
import threading
import time
import tkinter as tk
from collections.abc import Callable, Collection
from enum import Enum
from tkinter import filedialog, messagebox, ttk
from typing import NamedTuple, NewType

from dexmart import cia402, mit, modbus, sdo
from dexmart import multidrive as md
from dexmart.errors import SafetyError, TorqueModeError
from dexmart.frame import Frame
from dexmart.motor import ENGINEER_LEVEL, NET_IO_X
from dexmart.nmt import NMT_ID
from dexmart.params import WRITE_TARGETS, parameter_at
from dexmart.pdo import SYNC_ID, default_cob_id

from . import log, theme
from .i18n import T
from .worker import JobCancelled, describe

CAPTURE_MAX = 200_000  # frames kept for saving (a 1 Mbit/s bus fills it in a few minutes)
SHOWN_MAX = 2000  # lines kept in the window
CL_DELAY_MAX = 600_000  # ms, the longest DELAY of a command list
_CANSEND = re.compile(r"\s*([0-9A-Fa-f]{1,3})#([0-9A-Fa-f.]*)\s*")


def parse_cansend(text: str) -> Frame:
    """'603#4000100000000000' -> Frame. Raises ValueError with the reason."""
    m = _CANSEND.fullmatch(text)
    if m is None:
        raise ValueError(T("格式要像 603#4000100000000000（ID#資料，16 進位）"))
    hex_data = m[2].replace(".", "")
    if len(hex_data) % 2:
        raise ValueError(T("資料的 16 進位位數要是偶數"))
    return Frame(int(m[1], 16), bytes.fromhex(hex_data))  # Frame refuses > 7FFh and > 8 bytes


def parse_command_list(text: str) -> list[tuple[int, str, object]]:
    """(line number, "CMD", frame text) and (line number, "DELAY", ms) of an A_HMI .CL file. Blank lines are
    skipped; A_HMI repeats the previous line for anything it does not know, this raises ValueError."""
    steps = []
    for n, line in enumerate(text.splitlines(), 1):
        words = line.split()
        if not words:
            continue
        if words[0] == "CMD" and len(words) > 1:
            steps.append((n, "CMD", " ".join(words[1:])))
        elif (
            words[0] == "DELAY"
            and len(words) == 2
            and words[1].isdecimal()
            and 0 < int(words[1]) <= CL_DELAY_MAX
        ):
            steps.append((n, "DELAY", int(words[1])))
        else:
            raise ValueError(
                T(
                    "第 {n} 行不是 CMD 或 DELAY（1～{max} ms）：{line}",
                    n=n,
                    max=CL_DELAY_MAX,
                    line=line.strip(),
                )
            )
    if not any(kind == "CMD" for _n, kind, _v in steps):
        raise ValueError(T("檔案裡沒有 CMD"))
    return steps


def candump_line(t: float, frame: Frame, channel: str = "can0") -> str:
    return f"({t:.6f}) {channel} {frame.can_id:03X}#{frame.data.hex().upper()}"


def plan(controller, frame: Frame) -> "Send":
    """The read or stop this window may send at any level; ValueError naming why not otherwise."""
    node = frame.can_id - sdo.TX_BASE
    if 1 <= node <= 0x7F and len(frame.data) == 8 and frame.data[0] == 0x40:
        session = controller.session

        def read():
            with session.node_lock(node):  # the same lock the SDK holds for a whole transfer
                reply = session.sdo_exchange(node, frame.data)
                if len(reply) == 8 and reply[0] & 0xE0 == 0x40 and not reply[0] & 0x02:
                    # a segmented upload started: end it the way SdoClient does, so the next SDK read is clean
                    index, sub = int.from_bytes(frame.data[1:3], "little"), frame.data[3]
                    session.sdo_send(node, sdo.abort_request(index, sub, 0x08000000))
            return reply

        return Send("read", T("SDO 讀取 Node {n}", n=node), read)
    motors = controller.motors
    if frame.data == mit.EXIT_MOTOR_MODE:
        m = motors.get(frame.can_id)
        if m is not None and m.mit_capable:
            what = T("MIT FD（Node {n}）", n=frame.can_id)
            return Send("stop", what, m.disable, (m.node,), release=RunKind.MIT)
        raise ValueError(T("FD 只能送給已連線、可用 MIT 的 Node"))
    for n, m in motors.items():
        for obj in (m.multidrive(), m.multidrive_lite()):
            if obj.rpdo is None or frame.can_id != default_cob_id("rpdo", obj.rpdo, n):
                continue
            for name in ("FREE", "ISTOP"):
                for echo in (True,) if obj.lite else (True, False):
                    if frame.data == obj._mapping.pack(obj._values(name, echo, 0, 0), md.SIGNED):
                        call = getattr(obj, name.lower())
                        what = f"{'Multi-Drive Lite' if obj.lite else 'Multi-Drive'} {name}（Node {n}）"
                        release = RunKind.MULTI_DRIVE if name == "FREE" else None
                        return Send("stop", what, (lambda c=call, e=echo: c(echo=e)), (n,), release=release)
    raise ValueError(
        T(
            "只能送 SDO 讀取請求（600h+Node，第一個位元組 40）、MIT FD，以及已準備的 Multi-Drive／Lite FREE、ISTOP。"
            "其他幀可能讓馬達運轉，不送出。"
        )
    )


class ListState(Enum):
    """The command list. `MiniMasterWindow.at` is the line that runs now (RUNNING, STOPPING) or that
    開始執行 starts at (LOADED, PAUSED)."""

    EMPTY = "empty"
    LOADED = "loaded"
    RUNNING = "running"
    STOPPING = "stopping"  # 停止執行 while a line is on the worker; PAUSED once its result is in
    PAUSED = "paused"


class _Line:
    """A CMD of the list handed to send_frame; cancelled once its job found the list paused or reset."""

    cancelled = False


class RunKind(Enum):
    MIT = "MIT"
    CIA402 = "CiA 402"
    NET_IO = "Net IO"
    MULTI_DRIVE = "Multi-Drive"
    UART_BROADCAST = "UART broadcast"


class Holder(Enum):
    MIT = "MIT"
    CIA402 = "CiA 402"
    MULTI_DRIVE = "Multi-Drive"
    MULTI_DRIVE_LITE = "Multi-Drive Lite"
    MINI_MASTER = "Mini-Master"
    NET_IO = "Net IO"


class Send(NamedTuple):
    """A frame the window sends now. kind: "stop" (on the Tk thread), "read" (worker), "motion" (level 3:
    refusal check, confirm, worker; call(stop) with the job's stop predicate, passed as stop= to every SDK
    call that waits on a reply before it writes). nodes: those it may set running or stops. tx: the UART
    bytes shown with the reply (None on CAN, whose tap shows both directions). hold / release: the run it starts or ends on its
    nodes. mode: it changes the control mode (01-11, 6060h), refused on a node in motion. lite: a UART
    Multi-Drive Lite broadcast. net_io_stops: refused once a Net IO stop reached one of its nodes since the
    click or the list's confirm (SYNC applies an RPDO X that 全部取消 cleared)."""

    kind: str
    what: str
    call: Callable[..., object]
    nodes: tuple[int, ...] = ()
    tx: bytes | None = None
    hold: RunKind | None = None
    release: RunKind | None = None
    mode: bool = False
    lite: bool = False
    prepare: Callable[[], object] | None = None
    net_io_stops: bool = False


UnreportedFreeErrors = NewType("UnreportedFreeErrors", list[str])


class LinkSubIds:
    def __init__(self) -> None:
        self.full: set[int] = set()
        self.lite: set[int] = set()

    def of(self, lite: bool) -> set[int]:
        return self.lite if lite else self.full


def _torque_refusal() -> str:
    return T(
        "力矩模式（6060h = -1、4、10）與 6071h 只在 CiA 402 視窗送出（05-23 檢查與速度保護），Mini-Master 不送出。"
    )


def in_force(m, kind: RunKind) -> bool:
    """The SDK still has this run of m on: no acknowledged Disable Voltage, Net IO X not cleared, Multi-Drive
    motion sent (FREE does not clear that flag; Mini-Master forgets its own on FREE or SVOFF)."""
    if kind is RunKind.MIT:
        return m.mit_on
    if kind is RunKind.CIA402:
        return m.cia402().enabled
    if kind is RunKind.NET_IO:
        return m.net_io_on and m.net_io_writer is Holder.MINI_MASTER
    return any(o.motion_sent for o in (m.multidrive(), m.multidrive_lite()))


def _ended(m, kind: RunKind) -> bool:
    return kind is RunKind.MULTI_DRIVE or not in_force(m, kind)


_NMT = {0x01: "Start", 0x02: "Stop", 0x80: "Pre-operational", 0x81: "Reset Node", 0x82: "Reset Communication"}
_RPDO_BASES = {0x200: 1, 0x300: 2, 0x400: 3, 0x500: 4}
_EXPEDITED = {0x2F: 1, 0x2B: 2, 0x27: 3, 0x23: 4}  # SDO initiate download, expedited, size indicated: bytes
_CONTROLWORDS: dict[int, tuple[str, Callable]] = {
    cia402.DISABLE_VOLTAGE: ("Disable Voltage", lambda m, _s: m.cia402().disable_voltage()),
    cia402.QUICK_STOP: ("Quick Stop", lambda m, _s: m.cia402().quick_stop()),
    cia402.SHUTDOWN: ("Shutdown", lambda m, _s: m.cia402().shutdown()),
    cia402.ENABLE_OPERATION | cia402.HALT: ("Halt", lambda m, _s: m.cia402().halt()),
    cia402.SWITCH_ON: ("Switch On", lambda m, s: m.cia402().switch_on(confirm=True, stop=s)),
    cia402.ENABLE_OPERATION: (
        "Enable Operation",
        lambda m, s: m.cia402().enable_operation(confirm=True, allow_torque=False, stop=s),
    ),
    cia402.FAULT_RESET: ("Fault Reset", lambda m, s: m.cia402().fault_reset(stop=s)),
}
_PREPARED_WORDS = frozenset({cia402.SWITCH_ON, cia402.ENABLE_OPERATION, cia402.FAULT_RESET})
_CIA402_TARGETS: dict[int, Callable] = {
    0x6060: lambda c, v, s: c.set_mode(v, confirm=True, stop=s),
    0x60FF: lambda c, v, s: c.set_velocity(v, confirm=True, stop=s),
    0x607A: lambda c, v, s: c.set_position(v, confirm=True, stop=s),
}
# Multi-Drive command -> (DATA the SDK sends, method). "none": DATA1 = DATA2 = 0; "value": DATA1 = 0, DATA2 the
# value; "position": DATA1:DATA2 one signed 32-bit value (§15.1)
_MD_CALLS: dict[str, tuple[str, Callable]] = {
    "SVON": ("none", lambda o, _v, e, s: o.svon(confirm=True, echo=e, stop=s)),
    "ALM_RST": ("none", lambda o, _v, e, s: o.alarm_reset(confirm=True, echo=e, stop=s)),
    "NULL": ("none", lambda o, _v, e, _s: o.null(echo=e)),
    "SVOFF": ("none", lambda o, _v, e, _s: o.svoff(echo=e)),
    "BRAKE": ("none", lambda o, _v, e, _s: o.brake(echo=e)),
    "JG": ("value", lambda o, v, e, s: o.jog(v, confirm=True, echo=e, stop=s)),
    "NET_IO": (
        "value",
        lambda o, v, e, s: o.net_io(
            x := v & 0xFFFF, confirm=True, echo=e, stop=s if x else None, writer=Holder.MINI_MASTER
        ),
    ),
    "CMA": ("position", lambda o, v, e, s: o.move_absolute(v, confirm=True, echo=e, stop=s)),
    "CMR": ("position", lambda o, v, e, s: o.move_relative(v, confirm=True, echo=e, stop=s)),
    "IMR": ("position", lambda o, v, e, s: o.interrupt_move(v, confirm=True, echo=e, stop=s)),
    "CS": ("position", lambda o, v, e, s: o.set_position(v, confirm=True, echo=e, stop=s)),
    "SO": ("position", lambda o, v, e, s: o.set_origin(v, confirm=True, echo=e, stop=s)),
}


def plan_motion(controller, frame: Frame) -> Send:
    """A frame that `plan` refuses, decoded into the SDK call that sends it (access level 3 only: the caller
    checks the level). ValueError naming why not: no SDK call sends it, or 急停 could not stop its node."""
    cid, data = frame.can_id, frame.data
    motors = controller.motors
    if cid == NMT_ID and len(data) == 2 and data[0] in _NMT:
        command, node = data
        if node and node not in motors:
            raise ValueError(T("Node {n} 未連線：急停無法停止它，不送出。", n=node))
        nodes = tuple(sorted(motors)) if node == 0 else (node,)
        what = f"NMT {_NMT[command]}（{T('全部 Node') if node == 0 else f'Node {node}'}）"
        return Send(
            "motion",
            what,
            lambda stop: controller.nmt(command, node, confirm=True, stop=stop),
            nodes,
            net_io_stops=True,
        )
    if cid == SYNC_ID and not data:
        return Send(
            "motion",
            "SYNC",
            lambda _stop: controller.send_sync(confirm=True),
            tuple(sorted(motors)),
            net_io_stops=True,
        )
    node = cid if cid <= 0x7F else cid & 0x7F
    base = cid - node
    m = motors.get(node)
    if node and m is None and (base == 0 or base in _RPDO_BASES or base == sdo.TX_BASE):
        raise ValueError(T("Node {n} 未連線：急停無法停止它，不送出。", n=node))
    if base == 0 and m is not None and m.mit_capable and len(data) == 8:
        return _mit_motion(m, data)
    if base in _RPDO_BASES and m is not None:
        return _rpdo_motion(m, _RPDO_BASES[base], data)
    if base == sdo.TX_BASE and m is not None and len(data) == 8:
        return _sdo_motion(m, data)
    raise ValueError(
        T(
            "存取等級 3 可送：NMT、SYNC、MIT（FC、FE、控制幀）、已準備的 Multi-Drive／Lite RPDO，"
            "以及 SDO 快速寫入參數、Net IO（3014h）與 CiA 402 物件（6040h、6060h、607Ah、60FFh）。"
            "這一幀不屬於這些，不送出。"
        )
    )


def _mit_motion(m, data: bytes) -> Send:
    """FC through prepare() + enable() (arms the watchdog), FE through set_zero(), a control frame through
    send_mit() with the ranges prepare() read (tau capped; the watchdog sends FD 0.1 s after the last one)."""
    if data == mit.ENTER_MOTOR_MODE:
        return Send(
            "motion",
            f"MIT FC（Node {m.node}）",
            lambda _stop: m.enable(),
            (m.node,),
            hold=RunKind.MIT,
            prepare=m.prepare,
        )
    if data == mit.SET_ZERO:

        def prepare():
            if m.limits is None:
                m.prepare()

        what = f"MIT Set Zero（Node {m.node}）"
        return Send("motion", what, lambda _stop: m.set_zero(confirm=True), (m.node,), prepare=prepare)

    def command(_stop):
        limits = m.limits
        if limits is None:
            raise SafetyError(T("Node {n}：先送 FC（MIT 未準備）", n=m.node))
        values = mit.decode_command(data, limits)
        if mit.encode_command(*values, limits) != data:
            raise SafetyError(T("Node {n}：這個 MIT 幀重新編碼後不同，不送出。", n=m.node))
        m.send_mit(*values)

    return Send("motion", f"MIT {T('控制幀')}（Node {m.node}）", command, (m.node,), hold=RunKind.MIT)


def _rpdo_motion(m, n: int, data: bytes) -> Send:
    """A Multi-Drive / Lite command on the RPDO its prepare() found, through the MultiDrive method that sends
    the same frame (its speed limit, confirm and FREE on 急停 apply)."""
    for obj in (m.multidrive(), m.multidrive_lite()):
        if obj.rpdo != n or not obj.prepared or len(data) != obj._mapping.length:
            continue
        values = list(obj._mapping.unpack(data, md.SIGNED).values())
        cmd, d1, d2 = (values[0], 0, values[1]) if obj.lite else values
        table = md.LITE if obj.lite else md.MULTI_DRIVE
        names = {v: k for k, v in table.items()}
        echo = cmd in names
        name = names.get(cmd) if echo else None if obj.lite else names.get(cmd - md.NOECHO_OFFSET)
        label = "Multi-Drive Lite" if obj.lite else "Multi-Drive"
        if name not in _MD_CALLS:
            raise ValueError(T("{l} 沒有指令碼 {c}，不送出。", l=label, c=cmd))
        shape, call = _MD_CALLS[name]
        if shape == "position":
            value = (d1 & 0xFFFF) << 16 | d2 & 0xFFFF
            value -= (1 << 32) if value & (1 << 31) else 0
        elif d1 or (shape == "none" and d2):
            raise ValueError(T("{l} {c} 的 DATA 和 SDK 送出的不同，不送出。", l=label, c=name))
        else:
            value = d2
        what = f"{label} {name}" + ("" if shape == "none" else f" {value}") + f"（Node {m.node}）"
        if name == "NET_IO" and value & 0xFFFF:
            hold = RunKind.NET_IO
        else:
            hold = RunKind.MULTI_DRIVE if md.starts_motion(name) else None
        return Send(
            "motion",
            what,
            lambda stop: call(obj, value, echo, stop),
            (m.node,),
            hold=hold,
            release=RunKind.MULTI_DRIVE if name == "SVOFF" else None,
        )
    raise ValueError(
        T(
            "Node {n} RPDO{p}：不是已準備的 Multi-Drive／Lite RPDO（先在 Multi-Drive 視窗送過一次指令），不送出。",
            n=m.node,
            p=n,
        )
    )


def _sdo_motion(m, data: bytes) -> Send:
    """An expedited SDO download to a parameter (write_raw: range, level, read-back), to Net IO X
    (write_net_io: X = 0 on 急停) or to a CiA 402 object (the Cia402 method: prepare, caps, Disable Voltage
    on 急停). No torque mode and no 6071h: the CiA 402 window's 05-23 check and torque guard live there."""
    size = _EXPEDITED.get(data[0])
    if size is None:
        raise ValueError(T("只送快速 SDO 寫入（第一個位元組 2F、2B、27、23），不送出。"))
    index, sub = int.from_bytes(data[1:3], "little"), data[3]
    raw = int.from_bytes(data[4 : 4 + size], "little")
    where = f"{index:04X}h sub {sub:02X}h = {raw}（Node {m.node}）"
    nodes = (m.node,)
    param = parameter_at(index, sub)
    if param is not None and param[1] in WRITE_TARGETS and size == 2:
        pid, target = param
        return Send(
            "motion",
            f"{target.upper()} {pid} = {raw}（Node {m.node}）",
            lambda stop: m.write_raw(pid, raw, target, confirm=True, stop=stop),
            nodes,
            mode=pid == "01-11",
        )
    if (index, sub) == (NET_IO_X, 0) and size == 2:
        what = f"Net IO X = {raw:04X}h（Node {m.node}）"
        if raw:
            return Send(
                "motion",
                what,
                lambda stop: m.write_net_io(raw, confirm=True, stop=stop, writer=Holder.MINI_MASTER),
                nodes,
                hold=RunKind.NET_IO,
            )
        return Send("motion", what, lambda _stop: m.clear_net_io(confirm=True), nodes)
    if (index, sub) == (0x6040, 0) and size == 2:
        if raw not in _CONTROLWORDS:
            raise ValueError(T("6040h = {v} 沒有對應的 CiA 402 指令，不送出。", v=f"{raw:04X}h"))
        name, word = _CONTROLWORDS[raw]
        off = raw == cia402.DISABLE_VOLTAGE
        return Send(
            "motion",
            f"CiA 402 {name}（Node {m.node}）",
            lambda stop: word(m, stop),
            nodes,
            hold=None if off else RunKind.CIA402,
            release=RunKind.CIA402 if off else None,
            prepare=(lambda: _prepared_cia402(m)) if raw in _PREPARED_WORDS else None,
        )
    if (index, sub) == (0x6071, 0) or (
        (index, sub) == (0x6060, 0) and size == 1 and cia402.from_raw(raw, index) in cia402.TORQUE_MODES
    ):
        raise ValueError(_torque_refusal())
    if sub == 0 and index in _CIA402_TARGETS and size == cia402.OBJECTS[index][0]:
        value, target = cia402.from_raw(raw, index), _CIA402_TARGETS[index]
        return Send(
            "motion",
            f"CiA 402 {index:04X}h = {value}（Node {m.node}）",
            lambda stop: target(m.cia402(), value, stop),
            nodes,
            hold=RunKind.CIA402,
            mode=index == 0x6060,
            prepare=lambda: _prepared_cia402(m),
        )
    raise ValueError(T("{w}：Mini-Master 不寫這個物件（參數請用 2B 寫 16 位元），不送出。", w=where))


def _prepared_cia402(m):
    cia = m.cia402()
    if not cia.prepared:
        cia.prepare()
    return cia


def _stopped_unsent() -> str:
    return T("已按停止，未送出")


def parse_uart(text: str, add_check: bool, ascii: bool) -> tuple[bytes, bytes]:
    """(frame to send, its body) from what was typed. ValueError naming why not."""
    if ascii and not add_check:  # A_HMI sends the typed text as it is
        frame = text.strip().encode("ascii", errors="replace") + b"\r\n"
        # only ':' + uppercase hex pairs: what the check below reads must be what a receiver reads
        if re.fullmatch(rb":(?:[0-9A-F]{2})+\r\n", frame) is None:
            raise ValueError(T("格式要像 :11038000000567（ASCII：冒號加大寫 16 進位，含 LRC）"))
        try:
            return frame, modbus.ascii_body(frame)
        except modbus.ModbusFrameError as exc:
            raise ValueError(T("格式錯誤：{e}", e=exc)) from None
    try:
        data = bytes(int(t, 16) for t in text.split())
    except ValueError:
        try:
            data = bytes.fromhex(text)  # no spaces, as in A_HMI's ASCII command lists
        except ValueError:
            data = None
    if not data:
        raise ValueError(T("格式要像 11 03 80 00 00 05（16 進位位元組，以空白分開）"))
    if add_check:
        return modbus.encode(data, ascii), data
    if len(data) < 4 or modbus.crc16(data[:-2]) != int.from_bytes(data[-2:], "little"):
        raise ValueError(T("CRC 錯誤：勾選「加檢查碼」或輸入正確的 CRC"))
    return data, data[:-2]


def plan_uart(body: bytes) -> str:
    """What the frame is, when this window may send it; ValueError naming why not otherwise."""
    if len(body) == 6 and body[1] == modbus.READ and body[0] != modbus.BROADCAST:
        return T("讀取（FC3）站號 {n}", n=body[0])
    parsed = modbus.parse_multidrive(body)
    if parsed is not None:
        lite, rows = parsed
        table = modbus.UART_LITE if lite else modbus.UART_MULTI_DRIVE
        stops = {table[n] for n in modbus.UART_STOPS if n in table}
        if not lite:
            stops |= {c + modbus.NOECHO for c in stops}
        if all(cmd in stops for _sid, cmd, _d1, _d2 in rows):
            return f"{'Multi-Drive Lite' if lite else 'Multi-Drive'} " + T("停止")
    raise ValueError(
        T(
            "只能送讀取（FC3）以及每一列都是停止指令的 Multi-Drive／Lite 幀。其他幀可能寫入或讓馬達運轉，不送出。"
        )
    )


def plan_uart_motion(
    controller, body: bytes, jog_limit: Callable[[bool], str]
) -> tuple[str, bool, tuple[int, ...]]:
    """(what, lite, SubIDs) of a Multi-Drive / Lite broadcast with motion rows (access level 3). Every SubID must
    be a connected node (FREE goes to it on 急停); a JG stays within the Multi-Drive (lite: Lite) window's JG
    速度上限, jog_limit(lite) as typed there (empty: no JG). ValueError naming why not; writes (FC6) are refused."""
    parsed = modbus.parse_multidrive(body)
    if parsed is None:
        raise ValueError(T("UART 只送讀取（FC3）與 Multi-Drive／Lite 廣播；參數請在參數頁寫入，不送出。"))
    lite, rows = parsed
    table = modbus.UART_LITE if lite else modbus.UART_MULTI_DRIVE
    codes = set(table.values())
    noecho = set() if lite else {c + modbus.NOECHO for c in codes}
    jogs = {table["JG"]} | ({table["JG"] + modbus.NOECHO} & noecho)
    label = "Multi-Drive Lite" if lite else "Multi-Drive"
    for sid, cmd, d1, d2 in rows:
        if sid not in controller.motors:
            raise ValueError(T("SubID {n} 未連線：急停無法停止它，不送出。", n=sid))
        if cmd not in codes | noecho:
            raise ValueError(T("{l} 沒有指令碼 {c}，不送出。", l=label, c=cmd))
        if cmd in jogs:
            speed = d1 if lite else d2
            speed = speed - 0x10000 if speed > 0x7FFF else speed
            typed = jog_limit(lite).strip()
            limit = int(typed) if typed.isdecimal() and int(typed) <= 0x7FFF else 0
            if abs(speed) > limit:
                raise ValueError(
                    T(
                        "SubID {n}：JG {v} 超過 Multi-Drive 視窗的 JG 速度上限（{m}），不送出。",
                        n=sid,
                        v=speed,
                        m=limit,
                    )
                )
    ids = tuple(sorted({sid for sid, *_ in rows}))
    return f"{label} SubID {', '.join(map(str, ids))}", lite, ids


class MiniMasterWindow(tk.Toplevel):
    """Hidden until opened. The tap runs while the window is shown and 監聽 is on."""

    POLL_MS = 200

    def __init__(self, app):
        super().__init__(app)
        self.app = app
        self.title("Mini-Master")
        self.configure(background=theme.BG)
        self.capture: collections.deque = collections.deque(maxlen=CAPTURE_MAX)
        self._new: collections.deque = collections.deque()  # frames not shown yet (filled on other threads)
        self._session = None
        self._job = None
        self.steps: list[tuple[int, str, object]] = []
        self.list_state = ListState.EMPTY
        self.at = 0
        self._line: _Line | None = None  # the CMD on its way
        self._after: str | None = None  # the pending DELAY or next line
        self._script_gen = 0
        self._script_net_io_stop_counts: dict[int, int] = {}
        self.held: set[tuple[int, RunKind]] = set()
        self.pending: list[tuple[int, RunKind]] = []
        self.in_flight = 0
        self.subids = LinkSubIds()
        self.uart_send_lock = threading.Lock()
        outer = ttk.Frame(self, padding=12)
        outer.pack(fill="both", expand=True)
        self.hint = ttk.Label(outer, style="Muted.TLabel", wraplength=theme.em(44), justify="left")
        self.hint.pack(anchor="w")
        bar = ttk.Frame(outer)
        bar.pack(fill="x", pady=(6, 0))
        self.uart_bar = ttk.Frame(outer)
        self.add_check = tk.BooleanVar(value=True)
        self.as_chars = tk.BooleanVar(value=False)
        ttk.Checkbutton(self.uart_bar, text=T("加檢查碼"), variable=self.add_check).pack(side="left")
        ttk.Checkbutton(self.uart_bar, text=T("接收以字元顯示"), variable=self.as_chars).pack(
            side="left", padx=(12, 0)
        )
        self.entry = tk.StringVar()
        entry = ttk.Entry(bar, textvariable=self.entry, width=34, font="TkFixedFont")
        entry.pack(side="left")
        entry.bind("<Return>", lambda _e: self.send_frame())
        ttk.Button(bar, text=T("送出"), style="Accent.TButton", command=self.send_frame).pack(
            side="left", padx=6
        )
        self.listening = tk.BooleanVar(value=True)
        self.listen_box = ttk.Checkbutton(
            bar, text=T("監聽"), variable=self.listening, command=self._tap_changed
        )
        self.listen_box.pack(side="left", padx=(12, 0))
        ttk.Button(bar, text=T("清除"), command=self.clear).pack(side="right")
        ttk.Button(bar, text=T("存檔…"), command=self.save_dialog).pack(side="right", padx=6)
        self.script_bar = script_bar = ttk.Frame(outer)
        script_bar.pack(fill="x", pady=(6, 0))
        self.open_button = ttk.Button(script_bar, text=T("開啟指令清單…"), command=self.open_dialog)
        self.open_button.pack(side="left")
        self.start_button = ttk.Button(script_bar, text=T("開始執行"), command=self.start_list)
        self.start_button.pack(side="left", padx=(12, 0))
        self.stop_button = ttk.Button(script_bar, text=T("停止執行"), command=self.stop_list)
        self.stop_button.pack(side="left", padx=(6, 0))
        self.cycle = tk.BooleanVar(value=False)
        ttk.Checkbutton(script_bar, text=T("循環"), variable=self.cycle).pack(side="left", padx=(12, 0))
        lines = ttk.Frame(outer)
        lines.pack(fill="x", pady=(6, 0))
        self.listbox = tk.Listbox(
            lines, height=6, font="TkFixedFont", activestyle="none", exportselection=False, takefocus=0
        )
        for event in ("<Button-1>", "<B1-Motion>"):  # shows where the list is; a click picks nothing
            self.listbox.bind(event, lambda _e: "break")
        scroll = ttk.Scrollbar(lines, orient="vertical", command=self.listbox.yview)
        self.listbox.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.listbox.pack(side="left", fill="x", expand=True)
        self.text = tk.Text(outer, height=24, width=70, state="disabled", font="TkFixedFont")
        self.text.pack(fill="both", expand=True, pady=(8, 0))
        self.status = ttk.Label(outer, text="", style="Muted.TLabel")
        self.status.pack(anchor="w", pady=(4, 0))
        self._layout()
        self._go(ListState.EMPTY)
        self.protocol("WM_DELETE_WINDOW", self._close)
        self.withdraw()

    # ---------------------------------------------------------------- capture
    def _on_frame(self, direction: str, frame: Frame) -> None:  # RX thread or a sending thread
        item = (time.time(), direction, frame)
        self.capture.append(item)
        self._new.append(item)

    @property
    def uart(self) -> bool:
        controller = self.app.controller
        return controller is not None and not controller.can_frames

    def _layout(self):
        """CAN: cansend form and the bus monitor; UART: A_HMI's hex form and its two check boxes."""
        if self.uart:
            self.hint.configure(text=T("16 進位位元組，以空白分開，例如 11 03 80 00 00 05。"))
            self.uart_bar.pack(fill="x", pady=(4, 0), before=self.script_bar)
            self.listen_box.state(["disabled"])
        else:
            self.hint.configure(
                text=T("cansend 格式，例如 603#4000100000000000。")
                + "\n"
                + T("視窗開著並勾選「監聽」時才記錄；關閉視窗就停止記錄。")
            )
            self.uart_bar.pack_forget()
            self.listen_box.state(["!disabled"])

    def _tap_changed(self):
        controller = self.app.controller
        session = controller.session if controller is not None else None
        on = session is not None and self.listening.get() and self.state() != "withdrawn" and not self.uart
        if self._session is not None and (self._session is not session or not on):
            if self._session.tap == self._on_frame:
                self._session.tap = None
            self._session = None
        if on and session is not None:
            session.tap = self._on_frame
            self._session = session
            if self._job is None:
                self._job = self.after(self.POLL_MS, self._drain)

    def _drain(self):
        self._job = None
        lines = []
        while self._new:
            t, direction, frame = self._new.popleft()
            stamp = time.strftime("%H:%M:%S", time.localtime(t)) + f".{int(t % 1 * 1000):03d}"
            lines.append(f"{stamp}  {direction.upper()}  {frame.can_id:03X}#{frame.data.hex(' ').upper()}")
        if lines:
            self._append(lines)
        self.status.configure(text=T("已記錄 {n} 幀", n=len(self.capture)))
        if self._session is not None:
            self._job = self.after(self.POLL_MS, self._drain)

    def _append(self, lines):
        self.text.configure(state="normal")
        self.text.insert("end", "\n".join(lines) + "\n")
        extra = int(self.text.index("end-1c").split(".")[0]) - SHOWN_MAX
        if extra > 0:
            self.text.delete("1.0", f"{extra + 1}.0")
        self.text.see("end")
        self.text.configure(state="disabled")

    def clear(self):
        self.capture.clear()
        self._new.clear()
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.configure(state="disabled")

    def candump_text(self) -> str:
        channel = str(self.app.settings.get("channel", "can0"))
        return "".join(candump_line(t, f, channel) + "\n" for t, _d, f in list(self.capture))

    def save_dialog(self):
        dest = filedialog.asksaveasfilename(
            parent=self,
            title=T("存檔…"),
            defaultextension=".log",
            initialfile=time.strftime("candump-%Y%m%d-%H%M%S.log"),
            filetypes=[("candump", "*.log")],
        )
        if not dest:
            return
        try:
            with open(dest, "w", encoding="ascii") as f:
                f.write(self.candump_text())
        except OSError as exc:
            messagebox.showerror("Mini-Master", describe(exc), parent=self)

    # ---------------------------------------------------------------- send
    def _fail(self, text: str, then) -> None:
        """A box (the status bar while MIT streams), or then(text) for a command list."""
        if then is None:
            self.app.error("Mini-Master", text, parent=self)
        else:
            then(text)

    def _check(self, controller, text: str) -> Send:
        """What `text` sends now, under the rules of the module docstring; ValueError naming why not."""
        if self.uart:
            return self._check_uart(controller, text)
        frame = parse_cansend(text)
        try:
            return plan(controller, frame)
        except ValueError as exc:
            self._require_motion_level(exc)
        return plan_motion(controller, frame)

    def _require_motion_level(self, refused: ValueError) -> None:
        """Re-raise `refused` with the level-3 hint below level 3; at level 3 return, the caller tries motion."""
        if self.app.access_level < ENGINEER_LEVEL:
            raise ValueError(f"{refused}\n{T('存取等級 3 可送會讓馬達運轉的幀。')}") from None

    def _check_uart(self, controller, text: str) -> Send:
        transport = controller.transport
        frame, body = parse_uart(text, self.add_check.get(), transport.ascii)
        try:
            what = plan_uart(body)
        except ValueError as exc:
            self._require_motion_level(exc)
            what, lite, ids = plan_uart_motion(controller, body, lambda lite: self._md_page(lite).limit.get())
            motors = [controller.motors[i] for i in ids]
            subids, lock = self.subids, self.uart_send_lock

            def drive(stop):
                with lock:
                    for m in motors:
                        m._require_control()
                    driven = subids.of(lite)
                    new = set(ids) - driven
                    driven.update(ids)
                    try:
                        if stop():
                            raise SafetyError(_stopped_unsent())
                    except BaseException:
                        driven.difference_update(new)
                        raise
                    return transport.send_raw(frame)

            return Send("motion", what, drive, ids, frame, lite=lite)
        if body[0] == modbus.BROADCAST:
            return Send("stop", what, lambda: transport.send_raw(frame, listen=0.02), (), frame)
        return Send("read", what, lambda: transport.send_raw(frame), (), frame)

    def _md_page(self, lite: bool):
        return (self.app.md_lite_window if lite else self.app.md_window).page

    def send_frame(self, text=None, then=None, gen=None, net_io_stop_counts=None, alive=None):
        """Sends the typed frame, or text for a command list: then(None) when it is done, then(why) when it
        was not sent or failed (no box). gen: App.stop_gen when the command list was confirmed, so its frames
        open no box of their own; net_io_stop_counts: each of its nodes' Net IO stop count at that confirm;
        alive: False once the list was paused or reset, checked by the worker job right before it sends."""
        controller = self.app.controller
        if controller is None:
            if then is None:
                messagebox.showwarning(T("未連線"), T("請先連線"), parent=self)
            else:
                then(T("請先連線"))
            return
        try:
            send = self._check(controller, self.entry.get() if text is None else text)
        except ValueError as exc:
            return self._fail(str(exc), then)
        done = self._done(send, then)
        if send.kind == "stop":
            self._count_typed_stop(controller, send, gen)
            try:
                result = send.call()
                self._record(controller, send, True)
            except Exception as exc:  # a full TX queue or BUS-OFF: a command list must hear of it
                result = exc
            if send.release is RunKind.MIT:
                self.app.stop_written_net_io([controller.motors[n] for n in send.nodes])
            done(result)
        elif send.kind == "read":

            def read():
                if alive is not None and not alive():
                    raise JobCancelled(_stopped_unsent())
                return send.call()

            self.app.worker.submit(read, done, done)
        else:
            self._send_motion(send, done, then, gen, net_io_stop_counts, alive)

    def _count_typed_stop(self, controller, send: Send, gen) -> None:
        """A typed stop counts as a stop button: motion queued before it is not sent. The running command
        list's own stop line moves the list's count along, unless another stop was counted since."""
        counted = self.app.stop_gen
        for m in [controller.motors[n] for n in send.nodes] or [None]:
            self.app.count_stop(m)
        if gen is not None and gen == self._script_gen == counted:
            self._script_gen = self.app.stop_gen

    def _send_motion(self, send: Send, done, then, gen, net_io_stop_counts, alive=None) -> None:
        """Level 3: refused while MIT streams or another window controls a node; one confirm unless a command
        list was confirmed (gen); the job checks the stop count and the level again right before the SDK call.
        Every enable path of the other windows is queued on the same worker, after this job. A mode change is
        checked against this window's own runs again in the job: one queued before it may have started a run.
        A stop that lands while the frame goes out is sent again after it."""
        refusal = self._refusal(send.nodes, send.mode)
        if send.hold is not RunKind.NET_IO and not send.net_io_stops:
            net_io_stop_counts = {}
        elif net_io_stop_counts is None:
            net_io_stop_counts = {n: self.app.net_io_stop_count(n) for n in send.nodes}
        else:
            net_io_stop_counts = {n: net_io_stop_counts[n] for n in send.nodes}

        def stopped() -> bool:
            if alive is not None and not alive():
                return True
            return self.app.stop_pending_since(gen) or any(
                self.app.net_io_stopped_since(n, gen, count) for n, count in net_io_stop_counts.items()
            )

        if refusal is None and self.app.stopping():
            refusal = _stopped_unsent()
        if refusal is None and gen is None:
            gen = self.app.stop_gen
            if not self._confirm([send.what], send.nodes):
                return
            refusal = _stopped_unsent() if stopped() else self._refusal(send.nodes, send.mode)
        elif refusal is None and stopped():
            refusal = _stopped_unsent()
        if refusal is not None:
            return self._fail(refusal, then)
        controller, subids = self.app.controller, self.subids

        def require_level():
            if self.app.access_level < ENGINEER_LEVEL:
                raise SafetyError(T("存取等級不是 3，未送出"))

        def require_free():
            try:
                refusal = self._refusal(send.nodes, motors=controller.motors)
            except Exception as exc:
                log.error("Mini-Master window check failed", error=repr(exc))
                refusal = T("其他視窗的狀態正在改變，未送出；請再送一次。")
            if refusal is not None:
                raise SafetyError(refusal)

        def job():
            if stopped():
                raise JobCancelled(_stopped_unsent())
            require_level()
            for n in send.nodes if send.mode else ():
                if self.holds(controller.motors[n], queued=False):
                    raise SafetyError(self._mode_refusal(n))
            require_free()
            if send.prepare is not None:
                send.prepare()
                if stopped():
                    raise JobCancelled(_stopped_unsent())
                require_level()
                require_free()
            log.info("Mini-Master motion", what=send.what, nodes=list(send.nodes))
            before = {n for n in send.nodes if send.hold and in_force(controller.motors[n], send.hold)}
            sent = refused = False

            def stop() -> bool:
                nonlocal refused
                require_level()
                refused = stopped()
                return refused

            try:
                if stop():
                    raise SafetyError(_stopped_unsent())
                result = send.call(stop)
                sent = True
                return result
            except SafetyError as exc:
                if refused:
                    raise JobCancelled(_stopped_unsent()) from exc
                raise
            finally:
                self._record(controller, send, sent, before)
                if self.app.stop_gen != gen:
                    self._stop_again(controller, send, subids)

        pending = (
            [(n, send.hold or RunKind.UART_BROADCAST) for n in send.nodes] if send.hold or send.tx else []
        )

        def finish(result):
            self.in_flight -= 1
            for entry in pending:
                self.pending.remove(entry)
            done(result)

        self.in_flight += 1
        self.pending.extend(pending)
        self.app.worker.submit(job, finish, finish)

    def _record(self, controller, send: Send, sent: bool, before: Collection[int] = ()) -> None:
        """The run send started or ended on its nodes: a hold once the SDK has that run on, after a send that
        went out, or after one whose result is unknown when the run was off before it (before: the nodes
        where it was already on; those SDK flags outlive earlier runs). Net IO is not held here: the SDK's
        net_io_writer says whether this window wrote the X that is on. No Tk calls: the worker uses it."""
        for n in send.nodes:
            if send.release is not None and sent and _ended(controller.motors[n], send.release):
                self.held.discard((n, send.release))
            if (
                send.hold not in (None, RunKind.NET_IO)
                and in_force(controller.motors[n], send.hold)
                and (sent or n not in before)
            ):
                self.held.add((n, send.hold))

    def _stop_again(self, controller, send: Send, subids: LinkSubIds) -> None:
        """Worker thread, no Tk calls: the stops of this job's nodes once more (FD and Controller.run_stops;
        FREE to its SubIDs on UART: on_stop may have emptied the shared set before they went in). Raises when
        one did not go out."""
        if not controller.can_frames:
            ids = subids.of(send.lite)
            errors = self._md_page(send.lite)._uart_stop("FREE", set(send.nodes), controller.transport)
            if errors:
                ids.update(send.nodes)
            else:
                ids.difference_update(send.nodes)
        else:
            motors = [controller.motors[n] for n in send.nodes if n in controller.motors]
            errors = []
            for m in motors:
                try:
                    m.disable()
                except Exception as exc:
                    errors.append(f"Node {m.node}: {type(exc).__name__}: {exc}")
            errors += [e for errs in controller.run_stops(motors).values() for e in errs]
            if not errors:
                ended = {
                    (n, k) for n, k in set(self.held) if n in send.nodes and _ended(controller.motors[n], k)
                }
                self.held.difference_update(ended)
        if errors:
            raise SafetyError(T("停止沒有送出：{e}", e="; ".join(errors)))

    def holds(self, m, *, queued: bool = True) -> Holder | None:
        """This window started a run on m that the SDK still has on, a UART broadcast drove it (FREE on
        急停), or (queued) a send that may start one waits or runs on the worker. No Tk calls: control_holder
        and the worker use it."""
        kinds = {k for node, k in set(self.held) if node == m.node and in_force(m, k)}
        if in_force(m, RunKind.NET_IO):
            kinds.add(RunKind.NET_IO)
        if queued:
            kinds.update(kind for node, kind in list(self.pending) if node == m.node)
        if RunKind.MIT in kinds:
            return Holder.MIT
        driven = kinds or m.node in self.subids.full or m.node in self.subids.lite
        return Holder.MINI_MASTER if driven else None

    def drives(self) -> bool:
        """No Tk calls. Reads do not count: they never raise in_flight."""
        controller = self.app.controller
        motors = controller.motors.values() if controller is not None else ()
        return bool(self.in_flight) or any(self.holds(m) for m in motors)

    def busy(self) -> bool:
        return self.list_state in (ListState.RUNNING, ListState.STOPPING) or self.drives()

    def hand_back_cia402(self, node: int) -> None:
        """The CiA 402 window's Enable takes over a CiA 402 run this window started on node."""
        self.held.discard((node, RunKind.CIA402))

    @staticmethod
    def _mode_refusal(n: int) -> str:
        return T("Node {n}：Mini-Master 送出的指令讓它運轉中，請先停止再改控制模式，不送出。", n=n)

    def _done(self, send: Send, then):
        def done(result):
            if not self.winfo_exists():
                return
            if isinstance(result, BaseException):
                if isinstance(result, TorqueModeError):
                    result = SafetyError(_torque_refusal())
                return self._fail(f"{send.what}\n\n{describe(result)}", then)
            if send.tx is not None:  # UART: both directions in the window
                stamp = time.strftime("%H:%M:%S")
                shown = (
                    result.decode("ascii", errors="replace").strip()
                    if self.as_chars.get()
                    else " ".join(f"{b:02X}" for b in result)
                )
                self._append(
                    [
                        f"{stamp}  TX  " + " ".join(f"{b:02X}" for b in send.tx),
                        f"{stamp}  RX  {shown or T('無回應')}",
                    ]
                )
                self.status.configure(text=send.what)
            elif isinstance(result, bytes):
                self.status.configure(text=T("{w}：回覆 {r}", w=send.what, r=result.hex(" ").upper()))
            else:
                self.status.configure(text=T("已送出：{w}", w=send.what))
            if then is not None:
                then(None)

        return done

    def _refusal(self, nodes, mode: bool = False, motors=None) -> str | None:
        """Why a motion frame is not sent now. Windows and holders count on every node, not only these: one
        control path in the program. No Tk calls: the job checks again on the worker, after the jobs the
        other windows queued before it."""
        app = self.app
        if app.mit_active():
            return T("MIT 控制執行中，請先停止。")
        for window, name in (
            (app.md_window, "Multi-Drive"),
            (app.md_lite_window, "Multi-Drive Lite"),
            (app.mit_group, T("MIT 多軸控制")),
            (app.netio, "Net IO"),
        ):
            if window.shown:
                return T("{w} 視窗開著，不送出；請先關閉該視窗。", w=name)
        motors = app.controller.motors if motors is None else motors
        netio = app.netio.page
        for m in motors.values():
            holder = app.control_holder(m, own=False)
            if holder is None and m.net_io_on and m.net_io_writer is not Holder.MINI_MASTER:
                holder = Holder.NET_IO
            if holder is None and netio.motor is m and netio.motion_on() and not in_force(m, RunKind.NET_IO):
                holder = Holder.NET_IO
            if holder is not None:
                return T("Node {n}：{w} 控制中，不送出。", n=m.node, w=holder.value)
        for n in nodes if mode else ():
            if self.holds(motors[n]):
                return self._mode_refusal(n)
        return None

    def _confirm(self, lines: list[str], nodes, note: str = "") -> bool:
        motor = self.app.controller.motors[nodes[0]] if len(nodes) == 1 else None
        shown = lines if len(lines) <= 12 else [*lines[:12], "…"]
        text = T("以下幀可能讓馬達運轉：\n{l}\n\n請確認軸周圍淨空。", l="\n".join(shown))
        return self.app.confirm("Mini-Master", note + text, motor, name=motor is not None)

    def on_stop(self) -> UnreportedFreeErrors:
        """App.emergency_stop (Esc, 急停, disconnect, quit): the command list goes back to line 1; on UART, FREE
        to every SubID a level-3 broadcast drove (CAN runs stop through Controller.run_stops)."""
        self.reset_list()
        self.held.clear()
        controller = self.app.controller
        if controller is None or controller.can_frames:
            return UnreportedFreeErrors([])
        return UnreportedFreeErrors(self._free_uart(controller.transport))

    def free_after_broadcast(self, transport) -> list[str]:
        """Quit, before the port closes: waits for a broadcast on its way (its SubIDs registered after on_stop
        freed the set), then FREE to every SubID still driven; the errors."""
        if not self.uart_send_lock.acquire(timeout=2.0):
            return [T("Mini-Master 的廣播沒有在 2 秒內結束")]
        try:
            return self._free_uart(transport)
        finally:
            self.uart_send_lock.release()

    def report_free_failed(self, failed: UnreportedFreeErrors) -> None:
        self.app.error("Mini-Master", T("FREE 沒有送出，請立即切斷馬達電源！\n（{e}）", e="; ".join(failed)))

    def _free_uart(self, transport) -> list[str]:
        """FREE to every SubID a level-3 broadcast drove (forgotten once it went out); the errors. No Tk calls:
        the worker uses it too."""
        failed = []
        for lite in (False, True):
            ids = self.subids.of(lite)
            freed = set(ids)
            errors = self._md_page(lite)._uart_stop("FREE", freed, transport) if freed else []
            if not errors:
                ids.difference_update(freed)
            failed += errors
        return failed

    # ---------------------------------------------------------------- command list
    def open_dialog(self):
        path = filedialog.askopenfilename(
            parent=self, title=T("開啟指令清單…"), filetypes=[("Command List", "*.CL *.cl"), ("*", "*")]
        )
        if path:
            self.load_list(path)

    def load_list(self, path) -> None:
        """Reads the file and shows its lines at line 1; nothing is sent and no connection is needed. A file
        that does not parse keeps the list shown."""
        if self.list_state in (ListState.RUNNING, ListState.STOPPING):
            return
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                steps = parse_command_list(f.read())
        except (OSError, ValueError) as exc:
            self._fail(str(exc) if isinstance(exc, ValueError) else describe(exc), None)
            return
        self.reset_list()
        self.steps = steps
        self.listbox.delete(0, "end")
        for n, kind, value in steps:
            self.listbox.insert("end", f"{n:>4}  {kind} {value}")
        self._go(ListState.LOADED)

    def start_list(self) -> None:
        """Runs the list from `at`. Every CMD is checked against the send rules first, also when it resumes
        (the link, the level and the other windows may have changed while it was paused); motion frames
        (level 3) get one confirm, and the stop counts are taken again. Nothing goes out when a check fails."""
        if self.list_state not in (ListState.LOADED, ListState.PAUSED):
            return
        controller = self.app.controller
        if controller is None:
            self.app.warn(T("未連線"), T("請先連線"), parent=self)
            return
        motion: list[Send] = []
        for n, kind, value in self.steps:
            if kind != "CMD":
                continue
            try:
                send = self._check(controller, str(value))
            except ValueError as exc:
                self._fail(T("第 {n} 行：{e}", n=n, e=exc), None)
                return
            if send.kind == "motion":
                motion.append(send)
        gen = self.app.stop_gen
        counts = {n: self.app.net_io_stop_count(n) for s in motion for n in s.nodes}
        if motion:
            nodes = tuple(sorted(counts))
            refusal = self._refusal(nodes)
            if refusal is None and self.app.stopping():
                refusal = _stopped_unsent()
            if refusal is not None:
                self._fail(refusal, None)
                return
            where = self.list_state, self.at, self.steps
            note = (
                T("從第 {n} 行繼續。", n=self.steps[self.at][0]) + "\n"
                if self.list_state is ListState.PAUSED
                else ""
            )
            if not self._confirm(list(dict.fromkeys(s.what for s in motion)), nodes, note):
                return
            if (
                (self.list_state, self.at, self.steps) != where
                or self.app.controller is not controller
                or self.app.stop_pending_since(gen)
                or any(self.app.net_io_stopped_since(n, gen, c) for n, c in counts.items())
            ):
                refusal = _stopped_unsent()
            else:
                refusal = self._refusal(nodes)
            if refusal is not None:
                self._fail(refusal, None)
                return
        self._script_gen = gen
        self._script_net_io_stop_counts = counts
        self._go(ListState.RUNNING, self.at)
        self._next()

    def stop_list(self) -> None:
        """停止執行 (A_HMI Pause): stops the list only and sends nothing to the drive; what the last line
        started keeps running. A line already on the worker is not sent, so 開始執行
        continues after the last line that went out; an interrupted DELAY waits its whole time again."""
        if self.list_state is not ListState.RUNNING:
            return
        self._cancel_after()
        self._go(ListState.STOPPING if self._line is not None else ListState.PAUSED, self.at)

    def reset_list(self) -> None:
        """Back to line 1; a line on the worker is not sent. The stops themselves are the callers'."""
        self._cancel_after()
        self._line = None
        self._go(ListState.LOADED if self.steps else ListState.EMPTY)

    def _cancel_after(self) -> None:
        if self._after is not None:
            self.after_cancel(self._after)
            self._after = None

    def _go(self, state: ListState, at: int = 0) -> None:
        if self.steps:
            self.listbox.itemconfigure(min(self.at, len(self.steps) - 1), background="")
            self.listbox.itemconfigure(at, background=theme.MATCH_BG)
            self.listbox.see(at)
        self.list_state, self.at = state, at
        moving = state in (ListState.RUNNING, ListState.STOPPING)
        self.open_button.state(["disabled" if moving else "!disabled"])
        self.start_button.state(
            ["!disabled" if state in (ListState.LOADED, ListState.PAUSED) else "disabled"]
        )
        self.stop_button.state(["!disabled" if state is ListState.RUNNING else "disabled"])

    def _next(self) -> None:
        """Line `at`: a DELAY waits on the event loop, a CMD goes out through send_frame; the line after it
        only once its result is in."""
        self._after = None
        value = self.steps[self.at][2]
        if isinstance(value, int):  # DELAY ms
            self._after = self.after(value, self._advance)
            return
        line = self._line = _Line()

        def alive() -> bool:  # the worker job, right before it sends: no Tk calls
            if self._line is line and self.list_state is ListState.RUNNING:
                return True
            line.cancelled = True
            return False

        self.send_frame(
            value,
            lambda error: self._line_done(line, error),
            self._script_gen,
            self._script_net_io_stop_counts,
            alive,
        )

    def _line_done(self, line: _Line, error) -> None:
        """A failed line pauses the list at that line, with one box (opened from after(0): this may run in a
        worker done callback). A line that the pause kept from going out shows none."""
        if line is not self._line:  # the list was reset since
            return
        self._line = None
        if error is None:
            return self._advance()
        self._go(ListState.PAUSED, self.at)
        if not line.cancelled:
            text = T("指令清單停在第 {n} 行。", n=self.steps[self.at][0]) + f"\n\n{error}"
            self.after(0, self._fail, text, None)

    def _advance(self) -> None:
        self._after = None
        at = self.at + 1
        if at == len(self.steps):
            if not self.cycle.get():
                return self._go(ListState.LOADED)
            at = 0
        if self.list_state is ListState.STOPPING:
            return self._go(ListState.PAUSED, at)
        self._go(ListState.RUNNING, at)
        # from the event loop: a list of stops must not hold the window
        self._after = self.after(1, self._next)

    # ---------------------------------------------------------------- window
    def show(self):
        self.deiconify()
        self.lift()
        theme.keep_content_size(self)
        self._tap_changed()

    def _close(self):
        self.reset_list()
        self.withdraw()
        self._tap_changed()

    def on_connected(self, motor):
        self._layout()
        self._tap_changed()

    def on_disconnected(self):
        self.reset_list()
        self._layout()
        self._tap_changed()

    def destroy(self):  # language rebuild: the session must not keep calling into a dead window
        self._cancel_after()
        self._line = None
        if self._session is not None and self._session.tap == self._on_frame:
            self._session.tap = None
        self._session = None
        super().destroy()
