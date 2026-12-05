"""Main window, laid out like A_HMI V3.00 (manual UM-01-S0281 §1): menu bar, tabs 參數／監視資料／診斷,
quick toolbar down the right edge, connection status bottom-left. MIT control, CiA 402 control and Net IO open
as separate windows from the 工具 menu and the toolbar (MIT, 402, IO). 語言 switches the interface live."""

import collections
import itertools
import json
import platform
import sys
import threading
import time
import tkinter as tk
import zipfile
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from tkinter import messagebox, ttk
from typing import AbstractSet, Any, Literal, NamedTuple

from dexmart import Controller, __version__
from dexmart.errors import (
    SdoAbortError,
    SdoProtocolError,
    SdoTimeoutError,
    StopNotSentError,
)
from dexmart.models import get_model
from dexmart.motor import write_refusal

from . import detect, log, search, theme
from .daterange import LOG_NAME, MonthCalendar, RangePick, logged_days
from .i18n import LANGS, T, lang, set_lang
from .minimaster import Holder, LinkSubIds, RunKind, UnreportedFreeErrors
from .worker import (
    CANCELLED,
    CMD_DENY,
    FINE,
    FRAME_ERROR,
    LINK_ERROR,
    READY,
    REFUSED,
    TIME_OUT,
    JobCancelled,
    Worker,
    describe,
)

APP_VERSION = f"Dexmart HMI {__version__}"
PASSWORD = "225"  # as A_HMI (MD.h): it keeps a user out of engineer settings by mistake, it is not a secret
AUTO = "Auto"  # 驅動器型號: the DRIVERLIST file the firmware names; settings["model"]: the motor model
# comes from the 1008h device name only (--model on the command line names it for an unlisted drive)
_UNSET = object()


def unknown_model():
    """The model of a drive whose device name no model lists while 驅動器型號 is Auto: no peak torque, so
    Motor._require_control() refuses every control path (--model on the command line names a model)."""
    from dexmart.models import ModelSpec

    return ModelSpec(name=T("未辨識"), peak_torque_nm=0.0)


MANUAL_NAME = "DexmartHMI-Manual.pdf"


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


def hardware_label(version: str) -> str:
    """1009h with its board letter, 1 = A as the .ddi2 HWInfor page writes it; whether 1009h uses the same
    numbering is UNKNOWN (docs/ACCEPTANCE.md step 60)."""
    text = version.strip()
    if text.isascii() and text.isdigit() and 1 <= int(text) <= 26:
        return T("{v}（{c} 版）", v=text, c=chr(ord("A") + int(text) - 1))
    return version


def _tooltip(widget: tk.Widget, text: str, delay_ms: int = 500) -> None:
    """`text` in a small box left of `widget` while the pointer rests on it; gone on leave or click."""
    shown: dict = {}

    def show():
        shown.pop("job", None)
        win = tk.Toplevel(widget)
        win.wm_overrideredirect(True)
        tk.Label(win, text=text, bg=theme.PANEL, fg=theme.TEXT, relief="solid", bd=1, padx=6, pady=2).pack()
        win.update_idletasks()
        x = widget.winfo_rootx() - win.winfo_reqwidth() - 4
        y = widget.winfo_rooty() + (widget.winfo_height() - win.winfo_reqheight()) // 2
        win.wm_geometry(f"+{x}+{y}")
        shown["win"] = win

    def hide(_event=None):
        if job := shown.pop("job", None):
            widget.after_cancel(job)
        if win := shown.pop("win", None):
            win.destroy()

    def enter(_event):
        hide()
        shown["job"] = widget.after(delay_ms, show)

    widget.bind("<Enter>", enter, add="+")
    widget.bind("<Leave>", hide, add="+")
    widget.bind("<ButtonPress>", hide, add="+")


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


class FirstSearch(NamedTuple):
    backends: list[str]
    saved: dict


@dataclass
class MockLink:
    """The link settings the mock drives answer at; None = at any setting. Tests set it so that a search on a
    mock backend finds the drive only at the right bitrate, baud rate, protocol, framing and slave id. With
    no slave given a searched mock drive answers 255 and its node id, as the bench PJI106 does."""

    bitrate: int | None = None
    baud: int | None = None
    protocol: str | None = None
    line: tuple[int, str, int] | None = None  # data bits, parity, stop bits
    slave: int | None = None


MOCK_LINK = MockLink()


def _mock_drives(nodes: list[int]):
    from dexmart import MockDrive

    return [MockDrive(n, bitrate=MOCK_LINK.bitrate) for n in nodes]


def _mock_nodes(s: dict) -> list[int]:
    """The nodes the mock drives take from the Node IDs field (a search must not invent 32 of them)."""
    try:
        return parse_nodes(str(s.get("nodes", "6")))
    except ValueError:
        return [6]


def _open_controller(s: dict, nodes: list[int], sdo_timeout: float) -> Controller:
    channel = detect.normalize_channel(s["backend"], str(s["channel"]))
    if s["backend"] in UART_BACKENDS:
        serial_port = None
        if s["backend"] == "mock-uart":
            from dexmart.transport.mock import MockSerialPort

            serial_port = MockSerialPort(
                _mock_drives(nodes[:1] or [6])[0],
                slave=uart_slave(s),
                ascii=(MOCK_LINK.protocol or s["protocol"]) == "ascii",
                baud=MOCK_LINK.baud,
                port_baud=int(s["baud"]),
            )
        return Controller.uart(
            channel,
            int(s["baud"]),
            slave=uart_slave(s),
            protocol=s["protocol"],
            bytesize=int(s["bytesize"]),
            parity=s["parity"],
            stopbits=int(s["stopbits"]),
            serial_port=serial_port,
            sdo_timeout=sdo_timeout,
        )
    if s["backend"] == "socketcan":
        return Controller.socketcan(channel, sdo_timeout=sdo_timeout)
    if s["backend"] == "mock":
        from dexmart.transport.mock import MockTransport

        bus = MockTransport(_mock_drives(nodes) or None, bitrate=s.get("bitrate"))
        return Controller(bus, sdo_timeout=sdo_timeout)
    return Controller.pycan(s["backend"], channel, s["bitrate"], sdo_timeout=sdo_timeout)


def channel_from_text(backend: str, text: str) -> str:
    """The dialog shows 'can0  (UP)' / '0  candleLight ...': the transport takes the first word."""
    whole = detect.normalize_channel(backend, text)  # "can 1" typed with a space
    if whole != text.strip():
        return whole
    words = text.split()
    return detect.normalize_channel(backend, words[0] if words else "")


def channel_choices(backend: str, current: str, bitrate: int = 1_000_000) -> tuple[list[str], str, str]:
    """(combobox values, the one to select, a note under it). Keeps a detected current channel, else picks the
    first one that is up and says so; when nothing is found the typed text stays and the note says why."""
    found = detect.channels(backend)
    values = [c.label for c in found]
    want = channel_from_text(backend, current)
    kept = next((c for c in found if c.channel == want), None)
    pick = kept or next((c for c in found if c.up), None) or (found[0] if found else None)
    replaced = (
        T("{old} 不在，改用 {new}。", old=want, new=pick.channel) + "\n" if pick and not kept and want else ""
    )
    if not found:
        if backend == "gs_usb":
            why = detect.last_error()
            if sys.platform != "win32":
                return values, current, why
            note = T(
                "找不到 gs_usb 轉接器：確認 USB 已插上。Windows 請重新執行安裝程式並勾選 WinUSB 驅動"
                "（重裝會清空 driverlist 與 eds 資料夾，自己加的檔案先備份）。"
            )
            return values, current, note + (f"\n{why}" if why else "")
        if backend == "socketcan":
            return values, current, T("找不到 CAN 介面（/sys/class/net）。")
        if backend == "uart":
            why = detect.last_error()
            return (
                values,
                current,
                T("找不到序列埠：確認 USB 轉 RS-485 已插上。") + (f"\n{why}" if why else ""),
            )
        return values, current, ""
    if not pick.up:
        hint = (
            T("{c} 未啟用，請在終端機執行：", c=pick.channel) + "\n" + detect.down_hint(pick.channel, bitrate)
        )
        return values, pick.label, replaced + hint
    return values, pick.label, replaced + T("找到 {n} 個通道", n=len(found))


def search_after_failure(s: dict, exc: BaseException) -> bool:
    """A gs_usb connect that could not send (no ACK: the adapter is not on the motor bus) or that no node
    answered: with two adapters plugged in, the drive may sit on the other channel, so the search runs."""
    from dexmart.errors import SdoTimeoutError, TransportError

    if s["backend"] != "gs_usb":
        return False
    text = str(exc)
    return (isinstance(exc, TransportError) and "send failed" in text) or (
        isinstance(exc, SdoTimeoutError) and text.startswith("no node answered")
    )


def user_backends() -> list[str]:
    """Interfaces offered in 連線設定: what works on this OS. mock and mock-uart stay command-line options for
    tests and demos; socketcan is Linux only, gs_usb is offered on Windows (on Linux it detaches can0)."""
    return ["gs_usb" if sys.platform == "win32" else "socketcan", "uart"]


def search_backends(current: str) -> list[str]:
    offered = list(search.MOCK_BACKENDS) if current in search.MOCK_BACKENDS else user_backends()
    uart = current in UART_BACKENDS
    return [b for b in offered if (b in UART_BACKENDS) == uart]


UART_BACKENDS = search.UART_BACKENDS
# A_HMI's UART settings and their defaults (its shipped Init.txt: 115200, 8N1, RTU, RS485 on, SlaveID 255)
UART_DEFAULTS = {
    "baud": 115200,
    "protocol": "rtu",
    "bytesize": 8,
    "parity": "N",
    "stopbits": 1,
    "rs485": True,
    "slave": 255,
}
RS232_SLAVE = 17  # A_HMI DRIVER_ID_RS232: the id used when RS485 is not checked


def uart_slave(s: dict) -> int:
    return int(s["slave"]) if s.get("rs485", True) else RS232_SLAVE


BACKEND_LABELS = {"socketcan": "gs_usb（SocketCAN）", "uart": "UART"}  # gs_usb on Linux: can0


def backend_label(backend: str) -> str:
    return BACKEND_LABELS.get(backend, backend)


def action_outcome(result) -> dict:
    """Log fields for a finished job. A batch write (write_many) returns one result per row: it is ok only when
    no row failed or was left unrun, and the counts and failures go to the log."""
    if isinstance(result, list) and result and all(hasattr(r, "status") and hasattr(r, "id") for r in result):
        counts: dict[str, int] = {}
        for r in result:
            counts[r.status] = counts.get(r.status, 0) + 1
        failed = "; ".join(f"{r.id}: {r.error}" for r in result if r.status == "failed")
        bad = counts.get("failed", 0) + counts.get("not_run", 0)
        return {"ok": bad == 0, "rows": counts, **({"failed": failed} if failed else {})}
    return {"ok": True}


SCAN_NODES = list(search.CAN_NODES)
SCAN_WAIT = 0.3  # s the replies of a whole scan are collected: an SDO reply comes within a few ms


def scan_nodes(s: dict) -> list[int]:
    """Not while connected (gs_usb opens once)."""
    controller = _open_controller(s, _mock_nodes(s), 0.1)
    gap = 0.0 if s["backend"] in search.MOCK_BACKENDS else 200 / (int(s.get("bitrate") or 0) or 100_000)
    try:
        return controller.probe_nodes(SCAN_NODES, SCAN_WAIT, gap)
    finally:
        controller.close()


_LINE_PROBES: dict = {}  # (backend, channel) -> the serial port a running search keeps open


def _line_probe(a: "search.Attempt", base: dict):
    from dexmart.transport.modbus_serial import LineProbe

    key = (a.backend, a.channel)
    if key not in _LINE_PROBES:
        serial_port = None
        if a.backend == "mock-uart":
            from dexmart.transport.mock import MockSerialPort

            drive = _mock_drives(_mock_nodes(base)[:1] or [6])[0]
            serial_port = MockSerialPort(
                drive,
                slave=MOCK_LINK.slave or drive.node,
                also=() if MOCK_LINK.slave else (255,),
                ascii=(MOCK_LINK.protocol or a.protocol) == "ascii",
                baud=MOCK_LINK.baud,
                line=MOCK_LINK.line,
            )
        _LINE_PROBES[key] = LineProbe(detect.normalize_channel(a.backend, a.channel), serial_port)
    return _LINE_PROBES[key]


def close_probes() -> None:
    while _LINE_PROBES:
        _LINE_PROBES.popitem()[1].close()


def probe_attempt(a: "search.Attempt", base: dict):
    """One search attempt against the real adapter (or its mock). CAN: the nodes 1-127 that answer. UART: the
    first of the attempt's slave ids that answers a read of its 09-19 at the attempt's baud rate, protocol
    and framing, as a Found; the port stays open until close_probes(). An exception = the channel would not
    open."""
    if not a.uart:
        return scan_nodes({**base, "backend": a.backend, "channel": a.channel, "bitrate": a.rate})
    probe = _line_probe(a, base)
    probe.set_line(a.rate, a.bytesize, a.parity, a.stopbits)
    hit = probe.ask(a.slaves, a.protocol == "ascii")
    if hit is None:
        return None
    slave, node = hit
    return search.Found(a, () if node is None else (node,), slave, candidate=node is None)


CAN_FIELDS = {"bitrate": theme.bitrate, "nodes": lambda text: ",".join(map(str, parse_nodes(text)))}
UART_FIELDS = {
    "baud": theme.baud,
    "protocol": str,
    "bytesize": int,
    "parity": str,
    "stopbits": int,
    "slave": theme.slave,
}


class ConnectDialog(tk.Toplevel):
    """連線設定 (A_HMI §2 Step 2): on CAN the port settings become interface, channel, bitrate and node."""

    _searching = False
    connect_requested = False  # the operator took a find in the chooser: connect once the dialog closes

    def __init__(self, master, settings: dict, failed: BaseException | None = None):
        """failed: the gs_usb connect error that opened this dialog; it searches the gs_usb channels at once."""
        super().__init__(master)
        self.failed = failed
        self.title(T("連線設定"))
        self.resizable(False, False)
        self.configure(background=theme.BG)
        self.result = None
        self._stop = threading.Event()
        self._progress = ""
        self.vars = {k: tk.StringVar(value=str(v)) for k, v in settings.items() if k != "rs485"}
        self.rs485 = tk.BooleanVar(value=bool(settings.get("rs485", True)))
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
                self._backend_box(port),
            ),
            (port, T("通道"), self._channel_box(port)),
            (
                port,
                T("傳輸速率 (bit/s)"),
                ttk.Combobox(
                    port,
                    values=[str(b) for b in theme.BITRATES],
                    textvariable=self.vars["bitrate"],
                    width=14,
                    state="readonly",
                ),
                False,
            ),
            (
                port,
                T("鮑率 (bit/s)"),
                ttk.Combobox(
                    port, values=[str(b) for b in theme.BAUDS], textvariable=self.vars["baud"], width=14
                ),
                True,
            ),
            (port, T("資料位元"), self._choice(port, "bytesize", ("8", "7")), True),
            (port, T("同位檢查"), self._choice(port, "parity", ("N", "E", "O")), True),
            (port, T("停止位元"), self._choice(port, "stopbits", ("1", "2")), True),
            (comm, T("通訊協議"), ttk.Label(comm, text="CANopen + MIT"), False),
            (comm, T("通訊協議"), self._protocol_box(comm), True),
            (comm, "Node IDs", ttk.Entry(comm, textvariable=self.vars["nodes"], width=16), False),
            (comm, "RS-232 / RS-485", self._rs_radio_frame(comm), True),
            (comm, T("站號 (Slave ID)"), ttk.Entry(comm, textvariable=self.vars["slave"], width=16), True),
        ]
        counts: dict = {}
        self.rows = []  # (label, widget, None = always / True = UART only / False = CAN only)
        for frame, label, widget, *only in rows:
            r = counts.get(frame, 0)
            counts[frame] = r + 1
            text = ttk.Label(frame, text=label, width=14)
            text.grid(row=r, column=0, sticky="w", pady=3)
            widget.grid(row=r, column=1, sticky="w", pady=3)
            self.rows.append((text, widget, only[0] if only else None))
        self.slave_entry = rows[-1][2]
        self.protocol_box = rows[8][2]
        self.note = ttk.Label(port, style="Muted.TLabel", wraplength=theme.em(25), justify="left")
        self.note.grid(row=counts[port], column=0, columnspan=2, sticky="w", pady=(4, 0))
        self.search_button = button = ttk.Button(comm, text=T("自動搜尋"), command=self._search_clicked)
        button.grid(row=counts[comm], column=1, sticky="w", pady=(4, 0))
        if master.controller is not None or master._connecting:  # gs_usb opens once
            button.state(["disabled"])
        self.nodes_hint = ttk.Label(
            comm,
            text=T("例：6 或 1-4,6；MIT 只能用 1～15"),
            style="Muted.TLabel",
            justify="left",
        )
        self.nodes_hint.grid(row=counts[comm] + 1, column=0, columnspan=2, sticky="w", pady=(4, 0))
        self._refresh_channels()
        self.vars["backend"].trace_add("write", lambda *_: self._refresh_channels())
        bar = ttk.Frame(outer)
        bar.pack(fill="x", pady=(12, 0))
        ttk.Button(bar, text=T("取消"), command=self.destroy).pack(side="right")
        ttk.Button(bar, text="OK", style="Accent.TButton", command=self._ok).pack(side="right", padx=6)
        self.bind("<Return>", lambda _e: self._ok())
        self.bind("<Escape>", lambda _e: self.destroy())
        self.protocol("WM_DELETE_WINDOW", self.destroy)
        theme.center(self, master)
        theme.modal(self, master)
        if failed is not None:
            self.after_idle(lambda: self.winfo_exists() and self._search_clicked())

    def _backend_box(self, parent):
        """Shows labels (gs_usb（SocketCAN）); vars["backend"] keeps the backend name."""
        names = user_backends()
        self.backend_shown = shown = tk.StringVar(
            value=backend_label(self.vars["backend"].get())
        )  # keep a reference
        box = ttk.Combobox(
            parent, values=[backend_label(b) for b in names], state="readonly", textvariable=shown, width=18
        )
        box.bind("<<ComboboxSelected>>", lambda _e: self.vars["backend"].set(names[box.current()]))
        return box

    def _choice(self, parent, key: str, values) -> ttk.Combobox:
        return ttk.Combobox(parent, values=values, textvariable=self.vars[key], width=6, state="readonly")

    def _protocol_box(self, parent) -> ttk.Combobox:
        """Shows Modbus RTU / Modbus ASCII (A_HMI's names); vars["protocol"] keeps rtu / ascii."""
        names = {"rtu": "Modbus RTU", "ascii": "Modbus ASCII"}
        shown = tk.StringVar(value=names.get(self.vars["protocol"].get(), "Modbus RTU"))
        self._protocol_shown = shown  # keep a reference
        box = ttk.Combobox(
            parent, values=list(names.values()), textvariable=shown, width=14, state="readonly"
        )
        box.bind("<<ComboboxSelected>>", lambda _e: self._protocol_changed(list(names)[box.current()]))
        return box

    def _protocol_changed(self, protocol: str):
        """Choosing ASCII sets 8N1: the PJI drives use 8N1 for ASCII too, not the 7-bit Modbus ASCII
        default (bench 2026-11-16: 7E1, 7N2, 7O1 and 7N1 got no answer). The fields stay editable."""
        self.vars["protocol"].set(protocol)
        if protocol == "ascii":
            self.vars["bytesize"].set("8")
            self.vars["parity"].set("N")
            self.vars["stopbits"].set("1")

    def _rs_radio_frame(self, parent) -> ttk.Frame:
        frame = ttk.Frame(parent)
        ttk.Radiobutton(
            frame, text="RS-232", variable=self.rs485, value=False, command=self._rs485_changed
        ).pack(side="left")
        ttk.Radiobutton(
            frame, text="RS-485", variable=self.rs485, value=True, command=self._rs485_changed
        ).pack(side="left", padx=(8, 0))
        return frame

    def _rs485_changed(self):
        """A_HMI: without RS485 the id is fixed at 17 and the SlaveID box does not count."""
        self.slave_entry.state(["!disabled"] if self.rs485.get() else ["disabled"])

    def _channel_box(self, parent):
        self.channel_box = ttk.Combobox(parent, textvariable=self.vars["channel"], width=30)
        return self.channel_box

    def _refresh_channels(self):
        """Offer what is plugged in (SocketCAN interfaces / gs_usb adapters / serial ports) and pick one; typing
        still works. A UART link shows baud rate and slave id in place of bitrate and node ids."""
        uart = self.vars["backend"].get() in UART_BACKENDS
        for text, widget, only in self.rows:
            for w in (text, widget):
                w.grid() if only is None or only == uart else w.grid_remove()
        self.nodes_hint.grid_remove() if uart else self.nodes_hint.grid()
        self._rs485_changed()
        values, selected, note = channel_choices(
            self.vars["backend"].get(), self.vars["channel"].get(), int(self.vars["bitrate"].get())
        )
        self.channel_box.configure(values=values)
        self.vars["channel"].set(selected)
        self.note.configure(text=note)

    def _ok(self):
        if self._searching:
            return
        backend = self.vars["backend"].get()
        used, unused = (UART_FIELDS, CAN_FIELDS) if backend in UART_BACKENDS else (CAN_FIELDS, UART_FIELDS)
        try:
            result = {
                "backend": backend,
                "channel": channel_from_text(backend, self.vars["channel"].get()),
                "rs485": bool(self.rs485.get()),
                "sdo_timeout": theme.sdo_timeout(self.vars["sdo_timeout"].get()),
                **{key: check(self.vars[key].get()) for key, check in used.items()},
            }
        except ValueError as exc:
            self.nametowidget(".").error(T("連線設定"), T("數值錯誤：{e}", e=exc), parent=self)
            return
        for key, check in unused.items():  # a bad value is left out: the saved setting stays
            try:
                result[key] = check(self.vars[key].get())
            except ValueError:
                pass
        self.result = result
        self.destroy()

    def _saved_link(self, s: dict) -> dict:
        """The dialog's current link settings, the ones a search tries first (a bad value is left out)."""
        saved = {
            "backend": s["backend"],
            "channel": channel_from_text(s["backend"], s["channel"]),
            "protocol": s["protocol"],
        }
        checks = (
            ("bitrate", theme.bitrate),
            ("baud", theme.baud),
            ("slave", theme.slave),
            ("bytesize", int),
            ("stopbits", int),
            ("parity", str),
        )
        for key, check in checks:
            try:
                saved[key] = check(s[key])
            except (KeyError, ValueError):
                pass
        return saved

    def _search_clicked(self, first: FirstSearch | None = None, only: frozenset | None = None):
        """自動搜尋: every channel of the selected interface family (CAN or UART) at every setting (reads only).
        It runs on its own thread so the dialog keeps painting; the button becomes 停止, which ends the search
        between two attempts. The dialog cannot close meanwhile, because the search holds an adapter (gs_usb
        opens once). With `first`, it searches the slave ids that search left out, only on the (backend,
        channel) pairs in `only`."""
        if self._searching:
            self._stop.set()
            self.search_button.state(["disabled"])
            return
        connected = self.master.controller is not None or self.master._connecting
        if connected:
            self.search_button.state(["disabled"])
            return
        s = {k: v.get() for k, v in self.vars.items()}
        failed, self.failed = self.failed, None
        deep = first is not None
        if deep:
            backends, saved = first
        else:
            backends = ["gs_usb"] if failed else search_backends(s["backend"])
            saved = self._saved_link(s)
        out, planned = [], []
        self._stop.clear()

        def work():
            try:
                plan = search.plan(
                    backends,
                    saved,
                    channels=detect.channels,
                    bitrate_of=detect.can_bitrate,
                    deep=deep,
                    only=only,
                )
                planned.append(len({(a.backend, a.channel) for a in plan.attempts}))
                result = search.run(
                    plan,
                    lambda a: probe_attempt(a, s),
                    self._stop.is_set,
                    lambda a: setattr(self, "_progress", search.progress_text(a)),
                )
            except Exception as exc:
                result = exc
            try:
                close_probes()  # before poll() can see the result: a COM port opens exclusively on Windows
            finally:
                out.append(result)

        def poll():
            if not out:
                self.note.configure(text=self._progress)
                self.after(50, poll)
                return
            self._searching = False
            self.search_button.configure(text=T("自動搜尋"))
            self.search_button.state(["!disabled"])
            self.configure(cursor="")
            self.note.configure(text="")
            self._search_done(
                out[0], None if deep or failed else FirstSearch(backends, saved), failed, sum(planned)
            )

        self._searching = True
        self._progress = ""
        self.search_button.configure(text=T("停止"))
        self.configure(cursor="watch")
        threading.Thread(target=work, name="hmi-search", daemon=True).start()
        poll()

    def destroy(self):
        if not self._searching:
            super().destroy()

    def _search_done(
        self,
        outcomes,
        more: FirstSearch | None = None,
        failed: BaseException | None = None,
        channels_searched: int = 0,
    ):
        """With `more`, a search that found nothing offers the slave ids it left out."""
        title = T("自動搜尋")
        if isinstance(outcomes, Exception):
            log.info("search", error=f"{type(outcomes).__name__}: {outcomes}")
            if failed:
                self._failed_error(failed, channels_searched=channels_searched)
            else:
                messagebox.showerror(title, describe(outcomes), parent=self)
            return
        found = [o.found for o in outcomes if o.found]
        if found:  # what answered may not be a drive: only the operator's OK connects
            pick = FoundChooser(self, found).choose()
            try:
                self.grab_set()  # the chooser's grab ended with it: this dialog is modal again either way
            except tk.TclError:
                pass
            if pick is not None:
                self._apply(pick)
                if not self._stop.is_set():  # 停止: the form is filled, the operator presses OK
                    self._ok()
                    self.connect_requested = bool(self.result)
                return
            if not all(f.candidate for f in found):
                return
            if failed:
                self._failed_error(failed)
                return
        if failed:
            self._failed_error(failed, channels_searched=channels_searched)
            return
        if self._stop.is_set():
            self.note.configure(text=T("已停止"))
            return
        lines = [f"{o.label}：{o.note}" for o in outcomes]
        text = "\n\n".join(lines) or T("找不到可搜尋的通道。請確認轉接器已插上。")
        text = T("沒有通道找到驅動器。") + "\n\n" + text
        opened = search.opened_channels(outcomes)
        rest = (
            search.plan(*more, channels=detect.channels, deep=True, only=opened).attempts
            if more and opened
            else ()
        )
        if not rest:
            messagebox.showinfo(title, text, parent=self)
            return
        minutes = max(1, round(search.seconds(rest) / 60))
        ask = T("站號 33～254 還沒有搜尋，約需 {n} 分鐘，可隨時按「停止」。要繼續嗎？", n=minutes)
        if messagebox.askyesno(title, text + "\n\n" + ask, parent=self):
            self._search_clicked(first=more, only=opened)

    def _failed_error(self, failed: BaseException, *, channels_searched: int = 0):
        several = channels_searched > 1 and not self._stop.is_set()
        more = T("可能選到沒接馬達匯流排的通道；自動搜尋其他通道也沒有找到驅動器。") if several else ""
        self.nametowidget(".").error(T("連線"), describe(failed, more), parent=self)

    def _apply(self, found: "search.Found"):
        values = search.form_values(found)
        self.vars["backend"].set(values.pop("backend"))  # first: it refreshes the channel list
        self.backend_shown.set(backend_label(self.vars["backend"].get()))
        for key, value in values.items():
            self.vars[key].set(value)
        if found.attempt.uart:
            self._protocol_shown.set("Modbus ASCII" if found.attempt.protocol == "ascii" else "Modbus RTU")
            self.rs485.set(True)
            self._rs485_changed()


class FoundChooser(tk.Toplevel):
    """What a search found: one line each (channel, rate, node ids); OK or Enter takes the selected one."""

    def __init__(self, master, found: "list[search.Found]"):
        super().__init__(master)
        self.title(T("選擇連線"))
        self.resizable(False, False)
        self.configure(background=theme.BG)
        self.found, self.picked = found, None
        outer = ttk.Frame(self, padding=12)
        outer.pack(fill="both", expand=True)
        if all(f.candidate for f in found):
            heading = T("有裝置回應，請選一組：")
        else:
            heading = T("找到一組連線：") if len(found) == 1 else T("找到多組連線，請選一組：")
        ttk.Label(outer, text=heading).pack(anchor="w")
        self.listbox = box = tk.Listbox(
            outer, height=min(len(found), 10), width=60, exportselection=False, activestyle="none"
        )
        for f in found:
            box.insert("end", search.found_line(f))
        box.selection_set(0)
        box.pack(fill="x", pady=8)
        bar = ttk.Frame(outer)
        bar.pack(fill="x")
        self.cancel_button = ttk.Button(bar, text=T("取消"), command=self.destroy)
        self.cancel_button.pack(side="right")
        self.cancel_button.bind("<Return>", self._cancel_key)
        self.ok_button = ttk.Button(bar, text="OK", style="Accent.TButton", command=self._ok)
        self.ok_button.pack(side="right", padx=6)
        box.bind("<Double-Button-1>", lambda _e: self._ok())
        self.bind("<Return>", lambda _e: self._ok())
        self.bind("<Escape>", lambda _e: self.destroy())
        theme.center(self, master)
        theme.modal(self, master)

    def _cancel_key(self, _event):
        self.destroy()
        return "break"  # the window's own <Return> means OK

    def _ok(self):
        chosen = self.listbox.curselection()
        if chosen:
            self.picked = self.found[chosen[0]]
            self.destroy()

    def choose(self) -> "search.Found | None":
        self.wait_window(self)
        return self.picked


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
        if self.app.netio.page.motion_on():
            messagebox.showwarning(
                title,
                T("Net IO 仍開著會讓馬達運轉的輸入：請先在 Net IO 視窗按「全部取消」再執行。"),
                parent=self,
            )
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


class App(tk.Tk):
    def __init__(self, settings: dict):
        super().__init__()
        self.settings = {
            **UART_DEFAULTS,
            **settings,
        }  # __main__ merged the saved connection and the command line
        set_lang(theme.load_settings().get("lang", "zh_TW"))
        self.controller: Controller | None = None
        self.access_level = 0  # A_HMI 存取等級, 0 or 3: never saved, every start is level 0
        self._hweep_window = None  # the open 驅動器資料 window that lists HWEEP rows
        self.param_writes = 0  # batch parameter writes queued or running (submit_write)
        self.title("Dexmart HMI")
        self.geometry("1100x700")
        self.minsize(820, 570)
        self.motor = None
        self.online: set[int] = set()
        self.model_source: dict[int, str] = {}  # node -> "device_name" (1008h matched) or "dialog"
        self.overview = None
        self.axis_windows: dict = {}
        self.stop_gen = (
            0  # bumped by every stop: a confirmed Enable that has not run yet must not run after it
        )
        self._stops_all = 0
        self._stops_axis: collections.Counter[int] = collections.Counter()
        self.stop_threads: tuple[threading.Thread, ...] = ()
        self._net_io_stop_counts: dict[int, int] = {}
        self._net_io_stop_tickets = itertools.count(1)
        self._net_io_stops_pending: Counter[int] = Counter()
        self._net_io_stops_lock = threading.Lock()
        self._connecting = False
        self.calc_target = "eep"  # 小算盤 寫入對象: the last one written in this run (A_HMI's 數值 at start)
        self.retry_s = 10.0  # one offline node is read again this often (in turn when several are offline:
        # a dead read holds the worker for the SDO retries, about 3 s at the default timeout)
        self._probing = False
        self._last_retry = 0.0
        self._tried: dict[int, float] = {}  # offline node -> when it was last read
        self._watch_next = 0
        self._note_until = 0.0
        self._link_logged = FINE  # last link state written to the log
        self._link_hint = ""  # what to do about the CAN interface, shown while the link is not fine
        self.worker = Worker(self, self._set_status)
        log.setup(log.log_dir())
        theme.dialogs_follow_focus(self)
        self._crash_box_open = False
        log.install_crash_handlers(self, self._show_crash)
        log.info(
            "start",
            app=APP_VERSION,
            python=platform.python_version(),
            os=platform.platform(),
            **self.settings,
        )
        self.body = None
        self._build_menu()
        self._build()
        self.bind_all("<Escape>", lambda _e: self.emergency_stop(), add="+")
        self.protocol("WM_DELETE_WINDOW", self._quit)
        self.after(self.WATCH_MS, self._watch)
        self._config_lit = False
        self._config_job = self.after(self.CONFIG_BLINK_MS, self._config_blink)

    CONFIG_BLINK_MS = 500

    def _config_blink(self):
        self._config_tick()
        self._config_job = self.after(self.CONFIG_BLINK_MS, self._config_blink)

    def _config_tick(self):
        """C blinks, as A_HMI's Config. button does, while the current axis has an Apply-C write that no
        Configure has applied (Motor.config_pending)."""
        m = self.motor
        lit = m is not None and m.config_pending and not self._config_lit
        if lit != self._config_lit:
            self._config_lit = lit
            bg = theme.WARN if lit else theme.ACCENT
            self.btn_config.configure(bg=bg, activebackground=bg)

    def save(self):
        # the motor model is not saved: it comes from the device name, or from --model for this run
        connection = {k: v for k, v in self.settings.items() if k != "model"}
        theme.save_settings({"lang": lang(), "connection": connection})

    # ------------------------------------------------------------------ access level (A_HMI 存取等級)
    @property
    def access_level(self) -> int:
        return self._access_level

    @access_level.setter
    def access_level(self, level: int) -> None:
        self._access_level = level
        if self.controller is not None:
            self.controller.access_level = level

    def locked(self, entry) -> bool:
        """A row Motor refuses at this access level: not named and not written."""
        return entry is not None and write_refusal(entry, self.access_level) is not None

    def locked_ids(self, catalog) -> set[str]:
        return {pid for pid, e in (catalog or {}).items() if self.locked(e)}

    def require_level(self, title: str) -> bool:
        if self.access_level >= 3:
            return True
        self.warn(title, T("需要存取等級 3：到 進階 → 進階設定 輸入密碼。"))
        return False

    def set_access_level(self, level: int) -> bool:
        """False, with a status-bar note, while a batch parameter write is queued or running (submit_write):
        its rows were chosen for the level it started with, and Motor.write_many knows no access level."""
        if level != self.access_level and self.param_writes:
            log.info("access level refused", level=level, kept=self.access_level, writes=self.param_writes)
            self.note(
                T("參數寫入進行中，存取等級維持 {n}，寫入結束後再變更。", n=self.access_level), theme.DANGER
            )
            return False
        self.access_level = level
        log.info("access level", level=level)
        if level < 3:  # its HWEEP rows are level 3 only
            self._close_hweep()
        self._retitle()
        self.pages["params"]._fill()  # engineer-level names appear or go
        self.pages["od"].rename()
        for window in self.winfo_children():
            if type(window).__name__ == "FileWindow":
                window._fill()
        self.note(T("存取等級 {n}", n=level), theme.OK if level else theme.MUTED)
        return True

    def _close_hweep(self, m=None) -> None:
        """Close 驅動器資料 (level 3), or only when it shows motor m."""
        window = self._hweep_window
        if window is not None and (m is None or window.motor is m):
            if window.winfo_exists():
                window.destroy()
            self._hweep_window = None

    def send_access_level(self):
        """Write the level to the connected drives, as A_HMI does on Ok (Motor.write_access_level). Left out:
        an axis a control window holds (the SDO would hold up its MIT frames and trip the watchdog) and a
        drive without a parameter file (its writes are refused anyway). Every node goes into the log; an SDO
        abort (no such object in that firmware) is logged only, any other failure also shows in the status bar."""
        if self.controller is None:
            return
        level, motors, skipped, gen = self.access_level, [], [], self.stop_gen
        for node in sorted(self.online):
            m = self.controller.motors[node]
            (skipped if self.control_holder(m) else motors).append(m)

        def send():
            from dexmart.errors import SdoAbortError

            sent, refused, failed = [], {}, {}
            for m in motors:
                if self.stop_gen != gen:
                    refused[m.node] = "emergency stop"
                    continue
                try:
                    if m.driver is None and not m.verified:
                        refused[m.node] = "no parameter file"
                        continue
                    m.write_access_level(level, stop=lambda: self.stop_gen != gen)
                    sent.append(m.node)
                except SdoAbortError as exc:
                    refused[m.node] = str(exc)
                except Exception as exc:  # the next node still gets its level
                    failed[m.node] = f"{type(exc).__name__}: {exc}"
            log.info(
                "access level to drives",
                level=level,
                sent=sent,
                skipped=[m.node for m in skipped],
                refused=refused,
                failed=failed,
            )
            return failed

        def done(failed):
            if failed:
                nodes = ", ".join(map(str, failed))
                self.note(T("Node {n}：存取等級沒有寫入驅動器", n=nodes), theme.DANGER)

        self.worker.submit(send, done, lambda exc: log.info("access level to drives", error=repr(exc)))

    def _retitle(self):
        level = self.access_level
        self.title("Dexmart HMI" + ("　" + T("存取等級 {n}", n=level) if level else ""))

    def _show_crash(self, text: str):
        """After the traceback is logged: status bar while MIT runs (a modal box would hide the stop button,
        same rule as App.run), one dialog at a time otherwise (a failing periodic callback must not stack them)."""
        if self.mit_active() or self._crash_box_open:
            self.note(T("程式錯誤") + f"：{text.splitlines()[0]}", theme.DANGER)
            return
        self._crash_box_open = True
        try:
            messagebox.showerror(T("程式錯誤"), text)
        finally:
            self._crash_box_open = False

    # ------------------------------------------------------------------ layout
    def _build(self):
        self.fonts = theme.apply(self, lang())
        self.body = ttk.Frame(self)
        self.body.pack(fill="both", expand=True)
        header = tk.Frame(self.body, bg=theme.BANNER_BG)  # height follows the font, so scaling never clips it
        header.pack(side="top", fill="x")
        brand = ("TkHeadingFont", 15, "bold")
        self._icons = theme.window_icons(self)
        if self._icons:
            self.iconphoto(True, *self._icons)
        self._logo = theme.logo(self, brand)
        if self._logo is not None:
            self._logo_label = tk.Label(header, image=self._logo, bg=theme.BANNER_BG)
        else:
            self._logo_label = tk.Label(header, text="DEXMART", bg=theme.BANNER_BG, fg=theme.TEXT, font=brand)
        self._logo_label.pack(side="left", padx=(14, 0), pady=6)
        tk.Label(header, text="HMI", bg=theme.BANNER_BG, fg=theme.ACCENT, font=brand).pack(
            side="left", padx=(8, 0), pady=6
        )
        tk.Label(header, text=f"v{__version__}", bg=theme.BANNER_BG, fg=theme.MUTED).pack(
            side="right", padx=14
        )
        tk.Frame(self.body, bg=theme.BRAND_TEAL, height=3).pack(side="top", fill="x")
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

        def tool(text, tip, cmd, fg, bg=theme.BG, width=2):
            b = tk.Button(
                tools,
                text=text,
                command=cmd,
                fg=fg,
                bg=bg,
                activebackground=bg,
                activeforeground=fg,
                width=width,
                height=1,
                font=("TkHeadingFont", 13 if width == 2 else 10),
                relief="flat",
                bd=0,
                highlightthickness=1,
                highlightbackground=theme.BORDER,
                cursor="hand2",
            )
            _tooltip(b, tip)
            return b

        self.btn_connect = tool("✔", T("連線"), self.connect, theme.OK)
        self.btn_disconnect = tool("✖", T("中斷連線"), self.disconnect, theme.DANGER)
        top = [
            self.btn_connect,
            self.btn_disconnect,
            tool("MIT", T("MIT 控制"), self.open_mit, theme.ON_ACCENT, theme.ACCENT, width=3),
            tool("402", T("CiA 402 控制"), self.open_cia402, theme.ON_ACCENT, theme.ACCENT, width=3),
            tool("IO", T("Net IO"), self.open_netio, theme.ON_ACCENT, theme.ACCENT),
            tool("╬", T("多軸總覽"), self.open_overview, theme.ACCENT),
            tool("⚙", T("連線設定"), self.edit_settings, theme.ACCENT),
        ]
        for b in top:
            b.pack(side="top", pady=(6, 0), padx=6, ipadx=4, ipady=4)
        self.btn_config = tool("C", "Configure", self.configure_drive, theme.ON_ACCENT, theme.ACCENT)
        bottom = [
            tool("■", T("緊急停止 (Esc)"), self.emergency_stop, theme.ON_ACCENT, theme.STOP_BG),
            self.btn_config,
            tool("R", "Alarm Reset", self.alarm_reset, theme.ON_ACCENT, theme.DANGER),
        ]
        for b in bottom:
            b.pack(side="bottom", pady=(0, 6), padx=6, ipadx=4, ipady=4)

        axis = ttk.Frame(self.body, padding=(6, 4, 0, 0))
        axis.pack(side="top", fill="x")
        ttk.Label(axis, text=T("目前軸")).pack(side="left")
        self.axis_box = ttk.Combobox(axis, state="readonly", width=28)
        self.axis_box.pack(side="left", padx=(6, 0))
        self.axis_box.bind("<<ComboboxSelected>>", lambda _e: self._axis_picked())
        self._axis_nodes: list[int] = []

        self.notebook = ttk.Notebook(self.body)
        self.notebook.pack(side="left", fill="both", expand=True, padx=(6, 4), pady=(4, 2))

        from .od_page import OdPage
        from .pages import Cia402Window, DiagnosisPage, MitWindow, MonitorPage, NetIoWindow, ParamsPage

        self.pages = {}
        for key, title, cls in (
            ("params", T("參數"), ParamsPage),
            ("monitor", T("監視資料"), MonitorPage),
            ("diag", T("診斷"), DiagnosisPage),
            ("od", T("CANopen OD（物件字典）"), OdPage),
        ):
            page = cls(self.notebook, self)
            self.notebook.add(page, text=title)
            self.pages[key] = page
        self.show_od()
        self.mit = MitWindow(self)  # tool windows exist all the time, hidden until opened
        from .mit_group_window import MitGroupWindow

        self.mit_group = MitGroupWindow(self)
        self.cia402 = Cia402Window(self)
        self.netio = NetIoWindow(self)
        from .multidrive_window import MultiDriveWindow

        self.md_window = MultiDriveWindow(self, lite=False)
        self.md_lite_window = MultiDriveWindow(self, lite=True)
        from .minimaster import MiniMasterWindow

        self.minimaster = MiniMasterWindow(self)
        self._listeners = [
            *self.pages.values(),
            self.mit,
            self.mit_group,
            self.cia402,
            self.netio,
            self.md_window,
            self.md_lite_window,
            self.minimaster,
        ]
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
        view = cascade(
            "檢視",
            [
                ("驅動器資料", self.show_info),
                ("多軸總覽", self.open_overview),
                None,
                ("監視資料（另開視窗）", lambda: self.detach("monitor")),
                ("診斷（另開視窗）", lambda: self.detach("diag")),
                None,
            ],
        )
        self.od_var = tk.BooleanVar(value=self.settings.get("od") is True)
        od_label = "CANopen OD（物件字典）"
        view.add_checkbutton(label=T(od_label), variable=self.od_var, command=self._od_toggled)
        self._view_menu = view  # show_od() switches its last entry, this one
        self._menu_labels.append((view, view.index("end"), od_label))
        cascade(
            "工具",
            [
                ("MIT 控制", self.open_mit),
                ("MIT 多軸控制", self.open_mit_group),
                ("CiA 402 控制", self.open_cia402),
                ("Net IO", self.open_netio),
                ("Multi-Drive", lambda: self.md_window.show()),
                ("Multi-Drive Lite", lambda: self.md_lite_window.show()),
                ("Mini-Master", lambda: self.minimaster.show()),
                ("參數複製到多顆馬達…", self.open_copy),
                None,
                ("清除歷史紀錄", lambda: self.pages["monitor"].clear_history()),
                ("Reset Drive（NMT Reset Node）", self.reset_node),
            ],
        )
        cascade(
            "進階",
            [
                (
                    "進階設定",
                    lambda: self.refuse_modal_while_mit(T("進階設定")) or AdvancedDialog(self, self),
                ),
                (
                    "連線與更新",
                    lambda: self.refuse_modal_while_mit(T("連線與更新")) or TimingDialog(self, self),
                ),
            ],
        )
        lang_menu = tk.Menu(menu, tearoff=False)
        self.lang_var = tk.StringVar(value=lang())
        for code, label in LANGS.items():
            lang_menu.add_radiobutton(
                label=label, variable=self.lang_var, value=code, command=lambda c=code: self.set_language(c)
            )
        menu.add_cascade(label=T("語言") + " (Language)", menu=lang_menu)
        self._lang_index = menu.index("end")
        cascade(
            "幫助",
            [
                ("使用說明書", self.open_manual),
                ("檢視日誌", self.open_log),
                ("匯出診斷包…", self.export_diagnostics_dialog),
                ("關於", self.show_about),
            ],
        )
        self.configure(menu=menu)

    def _od_toggled(self):
        self.settings["od"] = self.od_var.get()
        self.save()
        self.show_od()
        self.pages["od"].refresh()
        if self.od_var.get():
            self.notebook.select(self.pages["od"])

    def show_od(self, uart: bool = False):
        """The OD tab, right after 診斷, follows 檢視 → OD. A UART link has no object dictionary: the tab and
        the menu entry are off while it is connected."""
        self._view_menu.entryconfigure("end", state="disabled" if uart else "normal")
        on = self.od_var.get() and not uart
        self.notebook.tab(self.pages["od"], state="normal" if on else "hidden")

    def _label_menu(self):
        for sub, index, text in self._menu_labels:
            sub.entryconfigure(index, label=T(text))
        self.nametowidget(self["menu"]).entryconfigure(self._lang_index, label=T("語言") + " (Language)")

    def set_language(self, code: str):
        """Rebuild every window in the new language; the connection and the drive state are kept."""
        if code == lang():
            return
        if self.mit_active():
            self.warn(T("語言"), T("MIT 控制執行中，請先停止再切換語言。"))
            self.lang_var.set(lang())
            return
        if self.cia402.active():  # the rebuild would drop the window while the drive stays enabled
            messagebox.showwarning(
                T("語言"), T("CiA 402 仍啟用或有指令未完成，請先按 Disable Voltage 再切換語言。")
            )
            self.lang_var.set(lang())
            return
        if any(w.page._busy or w.page.driven for w in (self.md_window, self.md_lite_window)):
            # the rebuild would forget which window drives a node, and a running send would lose its widgets
            messagebox.showwarning(
                T("語言"),
                T("Multi-Drive 視窗送過運轉指令或有指令未完成，請先關閉該視窗（會送 FREE）再切換語言。"),
            )
            self.lang_var.set(lang())
            return
        if self.minimaster.busy():
            self.warn(
                T("語言"),
                T(
                    "Mini-Master 的指令清單執行中，或它送出的指令讓馬達運轉中：清單按「停止執行」，馬達按 ■ 緊急停止 (Esc)，再切換語言。"
                ),
            )
            self.lang_var.set(lang())
            return
        if self.netio.page.motion_on():  # the new window would not know the input is on (as select_axis)
            messagebox.showwarning(
                T("語言"), T("Net IO 仍開著會讓馬達運轉的輸入：請先在 Net IO 視窗按「全部取消」再切換語言。")
            )
            self.lang_var.set(lang())
            return
        set_lang(code)
        for motor in (self.controller.motors if self.controller else {}).values():
            motor.reload_driver_texts()
        self.save()
        # rebuild after the menu callback returns: replacing the menubar from its own command loses it on X11
        self.after_idle(self._rebuild)

    def _rebuild(self):
        self._close_axis_windows()  # reopened in the new language on demand
        old = self.minimaster
        instant = self.netio.page.instant.get()
        for page in self._listeners:
            page.on_disconnected()
        for win in (
            self.mit,
            self.mit_group,
            self.cia402,
            self.netio,
            self.md_window,
            self.md_lite_window,
            self.minimaster,
            self.body,
        ):
            win.destroy()  # before the fonts change, so the old widgets are not laid out again
        self._label_menu()
        self._build()
        self._retitle()
        self.netio.page.instant.set(instant)
        self.minimaster.capture, self.minimaster.held, self.minimaster.pending, self.minimaster.subids = (
            old.capture,
            old.held,
            old.pending,
            old.subids,
        )
        if self.motor is not None:
            self._show_connection()
            for page in self._listeners:
                page.on_connected(self.motor)

    def _update_buttons(self):
        connected = self.controller is not None
        self.btn_connect.configure(state="disabled" if connected or self._connecting else "normal")
        self.btn_disconnect.configure(state="normal" if connected else "disabled")

    def _set_status(self, status: str, exc):
        if self.body is None or status == CANCELLED:  # a dropped job is not a link state
            return
        link = status if status in (TIME_OUT, FRAME_ERROR, LINK_ERROR) else FINE if status == FINE else None
        if link is not None and link != self._link_logged:  # each change once: a pulled cable, power off
            self._link_logged = link
            can = self._can_state() if link != FINE else ""
            # BUS-OFF does not end on its own (restart-ms is 0 unless set) and the HMI has no root to
            # restart the interface. ERROR-PASSIVE is what a powered-off motor gives (no ACK); by the CAN
            # rules the interface still sends and counts back down, so it is logged only (not checked alone
            # on the bench). ponytail: read once per link change; a BUS-OFF that comes later is not seen
            self._link_hint = (
                T("{c} 是 BUS-OFF，請在終端機執行：", c=self.settings["channel"])
                + " "
                + detect.restart_hint(str(self.settings["channel"]))
                if can == "BUS-OFF"
                else ""
            )
            log.info(
                "link", state=link, error="" if exc is None else f"{type(exc).__name__}: {exc}", can_state=can
            )
        text, colour = status_text(status)
        if self.controller is None and status in (FINE, READY):
            text, colour = status_text(READY)
        self.status_dot.configure(fg=colour)
        held = time.monotonic() < self._note_until
        if status == FINE and self.controller is not None and exc is None and held:
            return  # the polls report FINE twice a second: a note would be gone before it is read
        self._note_until = 0.0
        if link not in (None, FINE) and self._link_hint:
            text = f"{text}：{self._link_hint}"
        self.status_label.configure(text=text if exc is None else f"{text}：{exc}", fg=colour)

    def _can_state(self) -> str:
        """SocketCAN only: gs_usb through python-can (Windows) does not report the controller state."""
        if self.controller is None or self.settings.get("backend") != "socketcan":
            return ""
        return detect.can_state(str(self.settings["channel"]))

    NOTE_HOLD = 6.0  # seconds a note stays before the next "連線正常" may replace it

    def note(self, text: str, colour: str = theme.WARN):
        self._note_until = time.monotonic() + self.NOTE_HOLD
        self.status_label.configure(text=text, fg=colour)

    def warn_second_instance(self):
        messagebox.showwarning(
            APP_VERSION,
            T(
                "另一個 Dexmart HMI 已經在執行。\n兩個程式同時控制同一顆馬達時，停止命令與看門狗會互相干擾：請只用一個程式控制。"
            ),
        )

    # ------------------------------------------------------------------ helpers for pages
    def require_motor(self):
        if self.motor is None:
            self.warn(T("未連線"), T("請先連線"))
            return None
        return self.motor

    def submit_write(self, fn, done, error, *, keep: bool = False) -> None:
        """Queue a job that writes a batch of parameters. set_access_level refuses from here until the job's
        done or error callback has run (a job the emergency stop drops gets its error callback too)."""
        self.param_writes += 1

        def ended(callback):
            def call(result):
                self.param_writes -= 1
                callback(result)

            return call

        self.worker.submit(fn, ended(done), ended(error), keep=keep)

    def run(
        self, fn, done=None, what: str = "", *, keep: bool = False, on_error=None, writes_params: bool = False
    ):
        """Run fn() on the worker; errors pop up with `what` as title (status bar only while MIT runs).
        on_error(exc), if given, runs first on any failure, a cancelled job included (to reset a status line).
        writes_params: fn writes a batch of parameters (submit_write)."""

        def error(exc):
            if on_error is not None:
                on_error(exc)
            if isinstance(exc, JobCancelled):  # dropped by the emergency stop: no box to dismiss
                if what:
                    self.note(
                        T("已送出停止（FD）") + "　" + T("{what}：已按停止，未執行", what=what), theme.DANGER
                    )
                return
            log.info("action", what=what, error=f"{type(exc).__name__}: {exc}")
            # no modal box while MIT runs: it would hide the stop button
            if self.mit_active() and not isinstance(exc, StopNotSentError):
                self._set_status(T("{what} 失敗", what=what or T("錯誤")), exc)
                return
            messagebox.showerror(what or T("錯誤"), describe(exc))

        def ok(result):
            if what:
                log.info("action", what=what, **action_outcome(result))
            if done is not None:
                done(result)

        if writes_params:
            self.submit_write(fn, ok, error, keep=keep)
        else:
            self.worker.submit(fn, ok, error, keep=keep)

    def open_copy(self):
        if self.require_motor() is None:
            return
        from .copy_params import CopyDialog

        CopyDialog(self)

    def confirm(self, title: str, text: str, motor=None, *, name: bool = True) -> bool:
        """Yes/no warning. It starts with the node and model it acts on (the current axis unless a motor is
        given; name=False for a box that lists its own nodes). With a motor (control paths), a model taken
        from the connection settings instead of 1008h is named with its peak torque, and the answer is logged."""
        note = self.model_note(motor) if motor is not None else ""
        target = motor or self.motor
        head = f"Node {target.node}　{target.model.name}\n\n" if name and target is not None else ""
        answer = messagebox.askyesno(
            title, head + note + text, icon="warning"
        )  # the model warning comes first
        if motor is not None:
            log.info(
                "confirm",
                what=title,
                node=motor.node,
                model=motor.model.name,
                source=self.model_source.get(motor.node, "dialog"),
                answer=answer,
            )
        return answer

    def model_mark(self, m) -> str:
        """ "" when 1008h named the model; else where the model came from, for status lines."""
        source = self.model_source.get(m.node)
        if source == "device_name":
            return ""
        return T("（型號未辨識）") if source == "none" else T("（型號由 --model 指定）")

    def model_note(self, m) -> str:
        """ "" when 1008h named the model; else a warning that the tau cap follows the connection settings."""
        if (
            self.model_source.get(m.node) != "dialog"
        ):  # "none": no model, control is refused before any confirm
            return ""
        return (
            T(
                "注意：型號未自動辨識（device name：{d}）。力矩上限依啟動時指定的 {m}（峰值力矩 {t} Nm）；型號不對請按「否」。",
                d=m.identity.device_name,
                m=m.model.name,
                t=m.model.peak_torque_nm,
            )
            + "\n\n"
        )

    # ------------------------------------------------------------------ connection
    def edit_settings(self, failed: BaseException | None = None):
        if self.refuse_modal_while_mit(T("連線設定")):
            return
        dialog = ConnectDialog(self, self.settings, failed)
        self.wait_window(dialog)
        if dialog.result:
            self.settings.update(dialog.result)
            self.save()
            if dialog.connect_requested:
                self.connect(search_on_failure=False)

    def connect(self, search_on_failure: bool = True):
        if self.controller is not None or self._connecting:
            return
        self._connecting = True
        self._update_buttons()
        self.note(T("連線中…"), theme.MUTED)
        s = dict(self.settings)

        def open_bus():
            from dexmart.errors import SdoTimeoutError

            from .pages import pick_model

            nodes = parse_nodes(s["nodes"])
            # before the adapter opens: a bad name must not leave it claimed
            fallback = unknown_model() if s.get("model", AUTO) == AUTO else get_model(s["model"])
            controller = _open_controller(s, nodes, s["sdo_timeout"])
            try:
                if not controller.can_frames:  # one drive per UART link: its node is its 09-19
                    nodes = [controller.transport.read_node()]
                    if not 1 <= nodes[0] <= 127:
                        raise ValueError(f"09-19 (node id) is {nodes[0]}, not 1..127")
                online, sources = [], {}
                for n in nodes:
                    motor = controller.add_motor(n, fallback)  # offline nodes are kept, the overview retries
                    try:
                        # with upload retries; an abort or protocol error gives UNKNOWN
                        ident = motor.identity
                    except SdoTimeoutError:
                        log.info(f"node={n} offline")
                        continue
                    online.append(n)
                    sources[n] = pick_model(motor, ident)
                    motor.driver  # load here, off the Tk thread; a bad file sets driver_error
                    log.info(
                        f"node={n} online",
                        model=motor.model.name,
                        source=sources[n],
                        device=ident.device_name,
                        hw=ident.hardware_version,
                        fw=ident.firmware_version,
                        driver=motor.driver.source if motor.driver else None,
                        driver_error=motor.driver_error,
                        control=motor.control_allowed,
                        **{f"identity_{k}": v for k, v in motor.identity_errors.items()},
                    )
                if not online:
                    raise SdoTimeoutError(f"no node answered: {', '.join(map(str, nodes))}")
            except BaseException:
                controller.close()
                raise
            current = s.get("current") if s.get("current") in online else online[0]
            return controller, online, current, sources

        def done(result):
            self._connecting = False
            if isinstance(result, BaseException):
                self._update_buttons()
                self._set_status(READY, None)
                if isinstance(result, JobCancelled):
                    return
                log.info("connect", error=f"{type(result).__name__}: {result}")
                if search_on_failure and search_after_failure(s, result):
                    self.after(0, lambda: self.edit_settings(failed=result))
                else:
                    messagebox.showerror(T("連線"), describe(result))
                return
            # truncated to ms like the log's timestamps, so the connect record is included
            log.session_start = int(time.time() * 1000) / 1000.0
            log.info("connect", backend=s["backend"], channel=s["channel"], online=list(result[1]))
            controller, online, current, self.model_source = result
            controller.access_level = self.access_level
            self.minimaster.subids = LinkSubIds()
            self.controller = controller
            self.online = set(online)
            self._last_retry, self._tried = 0.0, {}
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
        s, m = self.connected_with, self.motor
        ident = m.identity
        if m.driver is None:
            mark = "   " + T("（無參數檔：只能原始讀取）")
        elif m.forced_file is not None:
            model, fw, version = m.forced_file
            mark = "   " + T("（指定參數檔 {f}）", f=f"{model}{fw} V{version:04d}")
        elif self.model_source.get(m.node) == "none":
            mark = "   " + T("（馬達型號未辨識：不可控制）")
        elif not m.control_allowed:
            mark = "   " + T("（可讀寫參數，不可控制）")
        else:
            mark = "   " + self.model_mark(m) if self.model_mark(m) else ""
        self.conn_text.configure(
            text=f"{backend_label(s['backend'])}:{s['channel']}   Node {m.node}   {m.model.name}   {ident.device_name}"
            f"   {ident.firmware_version}{mark}"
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
            self.warn(T("目前軸"), T("Node {n} 離線，不能切換。", n=node))
            return
        if self.mit_active():
            self.warn(T("目前軸"), T("MIT 控制執行中，請先停止再切換軸。"))
            return
        if self.cia402.active():  # same as MIT: the drive stays enabled and its window would be gone
            messagebox.showwarning(
                T("目前軸"), T("CiA 402 仍啟用或有指令未完成，請先按 Disable Voltage 再切換軸。")
            )
            return
        if self.netio.page.motion_on():  # the only window that shows it would point at another axis
            messagebox.showwarning(
                T("目前軸"), T("Net IO 仍開著會讓馬達運轉的輸入：請先在 Net IO 視窗按「全部取消」再切換軸。")
            )
            return
        self._close_hweep()
        for page in self._listeners:
            page.on_disconnected()
        self.motor = self.controller.motors[node]
        self.settings["current"] = node
        self.save()
        self._show_connection()
        for page in self._listeners:
            page.on_connected(self.motor)

    def driver_file_changed(self, m):
        """After Motor.use_driver_file(): every page reads its names, ranges and monitor items again."""
        from .pages import CalcDialog

        for window in list(self.axis_windows.values()):
            if window.node == m.node:  # its rows and links come from the old file; reopened on demand
                window.close()
        for window in self.winfo_children():
            if isinstance(window, CalcDialog) and window.motor is m:  # names and range of the old file
                window.destroy()
        self._close_hweep(m)  # its page names and range come from the old file
        if m is not self.motor:
            return
        for page in self._listeners:
            page.on_disconnected()
        self._show_connection()
        for page in self._listeners:
            page.on_connected(m)
        model, fw, version = m.forced_file or (AUTO, "", 0)
        self.note(T("驅動器型號") + "　" + (f"{model}{fw} V{version:04d}" if fw else AUTO), theme.OK)

    def disconnect(self):
        if self.controller is None:
            return
        self.emergency_stop()
        log.info("disconnect")  # after the FD
        log.session_start = None
        self._close_axis_windows()
        self._close_hweep()
        for page in self._listeners:
            page.on_disconnected()
        controller, self.controller, self.motor = self.controller, None, None
        self.online = set()
        self._update_buttons()
        self._refresh_axis_box()
        self.conn_text.configure(text="")
        self.run(controller.close, lambda _r: self._set_status(READY, None), T("中斷連線"), keep=True)

    # ------------------------------------------------------------------ menu / toolbar actions
    def can_only(self, title: str) -> bool:
        """True, with a box, on a UART link: this function needs CAN frames."""
        if self.controller is None or self.controller.can_frames:
            return False
        self.warn(title, T("{w} 需要 CAN 連線，UART 連線不能使用。", w=title))
        return True

    def open_mit(self):
        if not self.can_only(T("MIT 控制")):
            self.mit.show()

    def open_mit_group(self):
        if not self.can_only(T("MIT 多軸控制")):
            self.mit_group.show()

    def mit_active(self) -> bool:
        return self.mit.active() or self.mit_group.active()

    def motion_active(self) -> bool:
        """Some window may be sending motion frames, holding a drive enabled or stopping one: pollers keep their
        long floor and queue nothing extra ahead of a stop. Multi-Drive's motion_sent is not used: FREE never
        clears it, so the floor would stay for the whole session after one command."""
        c = self.controller
        return (
            self.stopping()
            or self.mit_active()
            or self.cia402.active()
            or self.minimaster.drives()
            or any(w.page.driven or w.page.queued for w in (self.md_window, self.md_lite_window))
            or (c is not None and (self._controlled() or any(m.net_io_on for m in c.motors.values())))
        )

    def refuse_modal_while_mit(self, title: str) -> bool:
        """True, with a status-bar note, while MIT streams: a modal dialog's grab would block the stop button."""
        if self.mit_active():
            self.warn(title, T("MIT 控制執行中，請先停止。"))
            return True
        return False

    def _box(self, show, title: str, text: str, parent, colour: str = theme.WARN) -> None:
        """The messagebox `show`, or the status bar while MIT streams (a modal box would hide the stop button)."""
        if self.mit_active():
            self.note(f"{title}：{text}".replace("\n", " "), colour)
        else:
            show(title, text, parent=parent)

    def warn(self, title: str, text: str, parent=None) -> None:
        self._box(messagebox.showwarning, title, text, parent, theme.DANGER)

    def error(self, title: str, text: str, parent=None) -> None:
        self._box(messagebox.showerror, title, text, parent, theme.DANGER)

    def info(self, title: str, text: str, parent=None) -> None:
        self._box(messagebox.showinfo, title, text, parent)

    def ask(
        self, title: str, text: str, parent=None, icon: Literal["question", "warning"] = "question"
    ) -> bool:
        """Yes/no; while MIT streams no box opens and the answer is no."""
        if self.mit_active():
            self.note(f"{title}：{T('MIT 控制執行中，請先停止。')}", theme.DANGER)
            return False
        if parent is None:
            return messagebox.askyesno(title, text, icon=icon)
        return messagebox.askyesno(title, text, icon=icon, parent=parent)

    def open_cia402(self):
        if not self.can_only(T("CiA 402 控制")):
            self.cia402.show()

    def open_netio(self):
        self.netio.show()

    def open_overview(self):
        from .pages import OverviewWindow

        if self.overview is not None:
            self.overview.deiconify()
            self.overview.lift()
            return
        self.overview = OverviewWindow(self)

    def open_axis_monitor(self, node: int, kind: str = "monitor"):
        """A window of one axis's 監視資料 (kind "monitor") or 診斷 ("diag"), independent of the current axis.
        Keyed by node for the monitor, (node, "diag") for diagnosis."""
        from .pages import AxisMonitorWindow

        if self.controller is None or node not in self.controller.motors:
            return
        if node not in self.online:
            self.warn(T("多軸總覽"), T("Node {n} 離線，不能切換。", n=node))
            return
        key = node if kind == "monitor" else (node, kind)
        window = self.axis_windows.get(key)
        if window is not None:
            window.deiconify()
            window.lift()
            return
        self.axis_windows[key] = AxisMonitorWindow(self, self.controller.motors[node], kind)

    def detach(self, kind: str):
        m = self.require_motor()
        if m is not None:
            self.open_axis_monitor(m.node, kind)

    WATCH_MS = 2000  # one node per tick; the overview window reads faster and takes over while it is open

    def _watch(self):
        """Liveness of every node while the overview is closed (bench 2026-11-16: without it a node that lost
        power stayed online and one that was silent at connect never came back). Not with one motor (its pages
        show a timeout themselves) and not while a window controls an axis (see _controlled)."""
        self.after(self.WATCH_MS, self._watch)
        c = self.controller
        if c is None or self.overview is not None or len(c.motors) < 2 or self._controlled():
            return
        nodes = sorted(c.motors)
        if self.probe(nodes[self._watch_next % len(nodes)]):
            self._watch_next += 1

    def _controlled(self) -> bool:
        """A window drives an axis: no read of a node that may be dead then. The session runs one SDO exchange
        at a time (Session._sdo_lock), so a CiA 402 stop word or the Net IO clear would wait behind that read
        for its timeout (review 2026-11-16: the stops themselves do not use the worker)."""
        motors = self.controller.motors.values()
        return (
            any(self.control_holder(m) for m in motors)
            or self.netio.page.motion_on()
            or bool(self.minimaster.in_flight)
        )

    def probe(self, node: int, read=None, then=None) -> bool:
        """Queue one read of a connected node: an SDO timeout marks it offline, an answer from an offline node
        marks it online again (one offline node per retry_s). read: the job for an online node (default 1001h),
        then(result) gets what it returned. False when the last probe is still out. A node that is not the
        current axis does not change the link status: the axis list and the overview name it."""
        from dexmart.errors import SdoAbortError, SdoTimeoutError

        from .pages import pick_model

        if self._probing:
            return False
        controller = self.controller
        was_online = node in self.online
        if not was_online:
            now = time.monotonic()
            if now - self._last_retry < self.retry_s or self._controlled():  # also with the overview open
                return True
            self._last_retry = now
            # the offline node that waited longest, not the one whose turn it is: with one timer for all of
            # them the round-robin could land on the same node every time (review 2026-11-16)
            node = min(
                (n for n in controller.motors if n not in self.online), key=lambda n: self._tried.get(n, 0.0)
            )
            self._tried[node] = now
        motor = controller.motors[node]

        def alive():
            # a real SDO read: identity is cached after the first success (bench 2026-10-07: a dead node
            # looked online again); identity itself was read at connect or by an earlier retry
            try:
                motor.read_error_register()
            except SdoAbortError:
                pass  # the node answered (a UART link refuses 1001h after a real read of its 8000h)
            if was_online:
                return None
            source = pick_model(motor, motor.identity)  # as at connect: model from 1008h, file loaded
            motor.driver
            return source

        def done(result):
            self._probing = False
            if self.controller is not controller:
                return
            if isinstance(result, SdoTimeoutError):
                if node in self.online:
                    self._last_retry = self._tried[node] = time.monotonic()
                    self.mark_offline(node)  # retried like any offline node
                return
            if isinstance(result, BaseException):
                return  # the status bar shows the error (current axis)
            if node not in self.online:
                if not was_online:
                    self.model_source[node] = result
                    self.mark_online(node)
                return
            if then is not None:
                then(result)

        done.quiet = self.motor is None or node != self.motor.node
        self._probing = True
        self.worker.submit(alive if read is None or not was_online else read, done, done)
        return True

    def mark_online(self, node: int):
        if node not in self.online:
            log.info("node online again", node=node)  # bench 2026-11-16: a drop left only the link line
            self.note(T("Node {n} 恢復連線", n=node), theme.OK)
        self.online.add(node)
        self._refresh_axis_box()
        for window in list(self.axis_windows.values()):
            if window.node == node:
                window.show_online(True)

    def mark_offline(self, node: int):
        if node in self.online:
            log.info("node offline", node=node)
            self.note(T("Node {n} 沒有回應，標為離線", n=node))
        self.online.discard(node)
        self._refresh_axis_box()
        for window in list(self.axis_windows.values()):
            if window.node == node:
                window.show_online(False)
        if self.motor is not None and self.motor.node == node:
            self.pages["monitor"].show_unknown()
            self.pages["diag"].show_unknown()

    def _close_axis_windows(self):
        for window in list(self.axis_windows.values()):
            window.close()
        if self.overview is not None:
            self.overview.close()

    def show_about(self):
        self.info(
            T("關於"),
            T(
                "{v}\n© 2026 創盟電子工業股份有限公司\n"
                "本軟體包含第三方開放原始碼元件，授權條款見安裝資料夾的 THIRD-PARTY-NOTICES.txt。\n"
                "部分型號的參數名稱與說明只有繁體中文。",
                v=APP_VERSION,
            ),
        )

    def open_manual(self):
        """The PDF ships beside the executable (zip, Setup.exe and .deb alike); from source it is in docs/."""
        import webbrowser

        folders = (Path(sys.executable).parent, Path(__file__).resolve().parents[2] / "docs" / "manual")
        for folder in folders:
            if (folder / MANUAL_NAME).is_file():
                webbrowser.open((folder / MANUAL_NAME).as_uri())
                return
        self.info(T("使用說明書"), T("找不到 {f}，請從安裝資料夾或下載的壓縮檔開啟。", f=MANUAL_NAME))

    def export_diagnostics_dialog(self):
        from tkinter import filedialog

        if self.refuse_modal_while_mit(T("匯出診斷包…")):
            return
        dest = filedialog.asksaveasfilename(
            title=T("匯出診斷包…"),
            defaultextension=".zip",
            initialfile=time.strftime("dexmart-hmi-diag-%Y%m%d-%H%M%S.zip"),
            filetypes=[("zip", "*.zip")],
        )
        if not dest:
            return
        try:
            self.export_diagnostics(Path(dest))
        except OSError as exc:
            self.error(T("匯出診斷包…"), describe(exc))
            return
        self.info(T("匯出診斷包…"), T("已存到 {p}", p=dest))

    def export_diagnostics(self, dest: Path) -> Path:
        """A zip for a bug report: the log files, settings.json, and what the window knows right now."""
        from dexmart.driverlist import EXTERNAL_DIR, scan_files

        lines = [
            APP_VERSION,
            f"python {platform.python_version()}",
            platform.platform(),
            f"exe {sys.executable}",
        ]
        lines += [f"settings {json.dumps(self.settings, ensure_ascii=False)}", f"log {log.path}"]
        try:
            scan = scan_files()
            lines += [f"driverlist {EXTERNAL_DIR.resolve()}: {len(scan.files)} file sets"]
            lines += [f"driverlist problem: {p}" for p in scan.problems]
        except Exception as exc:  # a duplicate file: say so, do not fail the export
            lines.append(f"driverlist problem: {exc}")
        for n, m in sorted(self.controller.motors.items()) if self.controller else []:
            if n not in self.online:
                lines.append(f"node={n} offline")
                continue
            ident = m.identity  # cached once read; no bus traffic here
            lines.append(
                f"node={n} model={m.model.name} source={self.model_source.get(n)} device={ident.device_name!r} "
                f"hw={ident.hardware_version!r} fw={ident.firmware_version!r} "
                f"driver={m.driver.source if m.driver else None} driver_error={m.driver_error!r} "
                f"control={m.control_allowed} identity_errors={m.identity_errors}"
            )
        self.save()  # settings.json shows the connection as it is now
        with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("info.txt", "\n".join(lines) + "\n")
            if self.minimaster.capture:  # Mini-Master bus capture, candump -l form
                z.writestr("candump.log", self.minimaster.candump_text())
            settings = theme._settings_path()
            if settings.is_file():
                z.write(settings, "settings.json")
            if log.path is not None:
                for file in sorted(log.path.parent.glob("hmi-*.log")):
                    z.write(file, f"logs/{file.name}")
            from .pages import cia402_log_path

            for file in (cia402_log_path(), cia402_log_path().with_suffix(".csv.1")):
                if file.is_file():  # every CiA 402 command and state change of the window
                    z.write(file, file.name)
        log.info("diagnostics exported", path=str(dest))
        return dest

    def open_log(self) -> None:
        """While a modal window holds the grab, a log window would get no clicks (dead scrollbar on Windows,
        where the menu stays clickable); it never borrows the grab, so it does not open then."""
        holder = self.grab_current()
        if holder is not None:
            title = holder.winfo_toplevel().title()
            self.note(T("請先關閉「{w}」視窗，再開啟日誌。", w=title))
            return
        LogWindow(self)

    def show_info(self):
        m = self.require_motor()
        if m is None:
            return
        # A_HMI shows HWEEP in 進階設定 only; level 0 and an MIT stream send no 3081h read
        hw = self.access_level >= 3 and not self.mit_active()

        from . import pages

        def hweep():
            if self.access_level < 3:  # it may have dropped while the job waited in the queue
                return None
            return pages.read_hweep(m)

        def show(result):
            text, found = result
            if found is None or self.access_level < 3 or self.mit_active() or self.motor is not m:
                self.info(T("驅動器資料"), text)
                return
            self._close_hweep()  # one at a time, so a drop of the level closes every copy
            section, page = found
            self._hweep_window = pages.DriveInfoWindow(
                self, m, [(T("驅動器"), text.splitlines()), section], page
            )

        def read():
            from dexmart.driverlist import EXTERNAL_DIR, scan_files

            ident = m.identity
            driver = m.driver
            folder = EXTERNAL_DIR.resolve()
            try:
                serial = m.read_serial_number() or "—"
            except (SdoAbortError, SdoProtocolError, SdoTimeoutError):
                serial = "—"
            extra = [T("識別讀取失敗：{e}", e=f"{k} {v}") for k, v in m.identity_errors.items()]
            if m.driver_error:
                extra.append(T("參數檔資料夾問題：{e}", e=m.driver_error))
            try:
                extra += [T("參數檔資料夾問題：{e}", e=p) for p in scan_files().problems]
            except Exception as exc:  # a duplicate file raises ConfigError; show it, do not fail the dialog
                extra.append(T("參數檔資料夾問題：{e}", e=exc))
            return "\n".join(
                [
                    f"Device name (1008h): {ident.device_name}",
                    f"Hardware (1009h): {hardware_label(ident.hardware_version)}",
                    f"Firmware (100Ah): {ident.firmware_version}",
                    f"SN (3082h): {serial}",
                    T(
                        "參數說明檔：{f}",
                        f=f"{driver.model}{driver.fw}_V{driver.version:04d}"
                        if driver
                        else T("無（只能原始讀寫）"),
                    ),
                    T(
                        "參數檔來源：{p}",
                        p=f"{driver.source} ({driver.origin if driver.published else T('外部，未驗證')})"
                        if driver
                        else "-",
                    ),
                    T(
                        "外部參數檔資料夾：{d}",
                        d=f"{folder}" + ("" if folder.is_dir() else " " + T("（不存在）")),
                    ),
                    *extra,
                ]
            )

        self.run(lambda: (read(), hweep() if hw else None), show, T("驅動器資料"))

    def alarm_reset(self):
        m = self.require_motor()
        if (
            m
            and not self.refuse_modal_while_mit("Alarm Reset")
            and self.confirm(
                "Alarm Reset",
                T(
                    "送出 Alarm Reset？\n警報解除後，先前的運轉指令可能繼續執行：請確認軸周圍淨空。\n通訊逾時（alarm 21）無法用此解除：CiA 402 模式用 CiA 402 視窗的 Fault reset，其他模式需 Reset Drive。"
                ),
            )
        ):
            self.run(lambda: m.alarm_reset(confirm=True), None, "Alarm Reset")

    def configure_drive(self, m=None, *, question: str = "", then=None, valid=None):
        """m: 驅動器資料's motor, which is the current axis (the window closes on an axis switch). question:
        the confirm text in place of the default (A_HMI's notice after a page change). then: runs after an
        acknowledged Configure. valid: the caller's flow condition (DriveInfoWindow.flow), checked after the
        confirm and again on the worker right before the Configure; False sends nothing."""
        if m is None:
            m = self.require_motor()
        if m is None:
            return
        motor, gen = m, self.stop_gen

        def send() -> bool:
            if valid is not None and not valid():
                return False
            motor.configure(confirm=True)
            return True

        def done(sent):
            if not sent:
                return
            self.note(T("Configure 已送出"), theme.OK)
            if then is not None:
                then()

        if (
            not self.refuse_modal_while_mit("Configure")
            and not self.refuse_while_controlled("Configure", m)
            and self.confirm(
                "Configure",
                question or T("送出 Configure？\nRAM 中生效方式為 C 的參數會生效（不會寫入 EEP）。"),
            )
            and self.still_free_after_confirm("Configure", m, gen)
            and (valid is None or valid())
        ):
            self.run(send, done, "Configure")

    def reset_node(self):
        """CAN: NMT Reset Node. UART: A_HMI's 重置驅動器, a DTR pulse (what it resets depends on the adapter's
        wiring); A_HMI asks nothing, here the same confirm as on CAN."""
        m = self.require_motor()
        if m is None or self.refuse_modal_while_mit("Reset Drive"):
            return
        controller = self.controller
        if not controller.can_frames:
            if self.confirm("Reset Drive", T("送出重置訊號（DTR）：驅動器可能重新開機並放掉出力。繼續？")):
                self.run(controller.transport.pulse_dtr, None, "Reset Drive")
            return
        if self.confirm(
            "Reset Drive", T("NMT Reset Node：驅動器重新開機並放掉出力，RAM 回到 EEP 的值。繼續？")
        ):
            self.mit.stop_stream()
            self.run(lambda: controller.nmt_reset_node(m.node, confirm=True), None, "Reset Drive")

    def count_stop(self, m=None) -> None:
        """Every stop button counts here, at the press. m: the one axis it was pressed for (MIT Disable, a
        CiA 402 stop word); None when it stops every axis (the emergency stop)."""
        self.stop_gen += 1
        if m is None:
            self._stops_all += 1
        else:
            self._stops_axis[m.node] += 1

    def stops_for(self, m) -> tuple[int, int, int]:
        return self._stops_all, self._stops_axis[m.node], m.stop_count

    def emergency_stop(self):
        failed = self._emergency_stop()
        if failed:
            self.after(0, self.minimaster.report_free_failed, failed)

    def _emergency_stop(self) -> UnreportedFreeErrors:
        """FD to every motor right now on the Tk thread (disable() is lock-free), then the registered
        Multi-Drive / CiA 402 stops on a side thread so a slow SDO never delays an FD."""
        self.count_stop()
        self.worker.clear()  # dropped jobs get JobCancelled: their pending flags and buttons reset themselves
        controller = self.controller
        self.mit._enabling = False
        # FD first, to every motor: nothing below may delay or skip it (the log line comes after)
        fd_errors = controller.disable_all(stops=False) if controller is not None else {}
        if controller is not None:
            log.info("emergency stop", nodes=sorted(controller.motors), fd_errors=fd_errors or None)
        try:
            self.mit.stop_stream()  # frames after the FD meet a disabled drive
        except Exception:
            pass
        try:
            self.mit_group.page.stop_streams()
        except Exception:
            pass
        self.netio.page.clear_ticks()
        if controller is None:
            return self._stop_minimaster()
        motors = list(controller.motors.values())
        net_io = [m for m in motors if m.net_io_on]
        cia402 = {m.node for m in motors if m._cia402 is not None}
        self._start_stops(lambda failed: self._run_stops(controller, motors, failed), net_io, cia402)
        free_failed = self._stop_minimaster()
        if fd_errors:
            detail = "; ".join(f"Node {n}: {', '.join(e)}" for n, e in sorted(fd_errors.items()))
            log.error("emergency stop: FD not sent", detail=detail)
            messagebox.showerror(
                T("緊急停止"), T("停止命令沒有送出，請立即切斷馬達電源！\n（FD 送出失敗：{e}）", e=detail)
            )
        if controller is not None and not controller.can_frames:
            for window in (self.md_window, self.md_lite_window):  # FREE to the SubIDs they drove
                window.page.close_stop()
            self.note(T("UART 連線沒有停止命令：Net IO 請按「全部取消」，必要時切斷電源。"), theme.DANGER)
            return free_failed
        self.note(T("已送出停止（FD）"), theme.DANGER)
        return free_failed

    def _stop_minimaster(self) -> UnreportedFreeErrors:
        try:
            return self.minimaster.on_stop()
        except Exception as exc:
            log.error("emergency stop: Mini-Master stop failed", error=repr(exc))
            return UnreportedFreeErrors([])

    def _start_stops(self, run, net_io, cia402: AbstractSet[int] = frozenset()) -> None:
        failed: dict[int, list[str]] = {}
        thread = threading.Thread(target=run, args=(failed,), name="hmi-estop", daemon=True)
        thread.start()
        self.stop_threads = (*self.stop_threads, thread)
        self.after(100, lambda: self._await_stops(thread, failed, net_io, cia402))

    def stop_written_net_io(self, motors) -> None:
        """FD does not stop a run a Net IO input started (bench 2026-11-16): X = 0 where this session wrote X."""
        self.count_net_io_stops(motors)
        live = self.controller.motors if self.controller is not None else {}
        motors = [m for m in motors if m._net_io_written and live.get(m.node) is m]
        if self.netio.page.motor in motors:
            self.netio.page.clear_ticks()
        if motors:
            self._start_net_io_stops(motors, lambda m: m._net_io_off())

    def stop_net_io(self, motors) -> None:
        """Motor.stop_net_io for each motor: also an X from before the connection."""
        self.count_net_io_stops(motors)
        self._start_net_io_stops(motors, lambda m: m.stop_net_io(confirm=True))

    def _start_net_io_stops(self, motors, off) -> None:
        def run(failed):
            for m in motors:
                try:
                    off(m)
                except Exception as exc:
                    failed.setdefault(m.node, []).append(f"{type(exc).__name__}: {exc}")

        self._start_stops(run, motors)

    def stopping(self) -> bool:
        return any(t.is_alive() for t in self.stop_threads)

    def stop_pending_since(self, gen: int) -> bool:
        return self.stop_gen != gen or self.stopping()

    def count_net_io_stops(self, motors) -> None:
        for m in motors:
            self._net_io_stop_counts[m.node] = next(self._net_io_stop_tickets)

    def pend_net_io_stops(self, motors) -> None:
        """From the worker: X = 0 for motors is due, scheduled later on Tk; end_net_io_stops after scheduling."""
        self.count_net_io_stops(motors)
        with self._net_io_stops_lock:
            self._net_io_stops_pending.update(m.node for m in motors)

    def end_net_io_stops(self, motors) -> None:
        with self._net_io_stops_lock:
            self._net_io_stops_pending.subtract(m.node for m in motors)
            self._net_io_stops_pending = +self._net_io_stops_pending

    def net_io_stopping(self, node: int) -> bool:
        return self.stopping() or node in self._net_io_stops_pending

    def net_io_stop_count(self, node: int) -> int:
        return self._net_io_stop_counts.get(node, 0)

    def net_io_stopped_since(self, node: int, gen: int, count: int) -> bool:
        return self.stop_gen != gen or self.net_io_stopping(node) or self.net_io_stop_count(node) != count

    @staticmethod
    def net_io_stopped_text(node: int) -> str:
        return T("已按停止，Node {n} 的 Net IO 沒有送出。", n=node)

    @staticmethod
    def _run_stops(controller, motors, failed: dict) -> None:
        """Side thread of the emergency stop: FD does not stop a drive in CiA 402 or Multi-Drive mode, these
        stops do. A CiA 402 object still enabled afterwards got no reply to its Disable Voltage."""
        failed.update(controller.run_stops(motors))
        for m in motors:
            c = getattr(m, "_cia402", None)
            if c is not None and c.enabled:
                failed.setdefault(m.node, []).append("CiA 402 Disable Voltage not acknowledged")

    def _await_stops(self, thread, failed: dict, net_io=(), cia402: AbstractSet[int] = frozenset()) -> None:
        """Tk thread: a box once the stop thread has ended with a stop that failed or was not acknowledged.
        It stays modal when a failed node had a CiA 402 object (src/dexmart_hmi/CLAUDE.md); otherwise it goes
        to the status bar while MIT streams on another axis.
        net_io: the motors whose Net IO X this session wrote (the stops clear it).
        cia402: the nodes that had a CiA 402 object when the stop started."""
        if thread.is_alive():
            self.after(100, lambda: self._await_stops(thread, failed, net_io, cia402))
            return
        self.stop_threads = tuple(t for t in self.stop_threads if t is not thread)
        page = self.netio.page
        if self.controller is not None and page.motor in net_io:
            page.refresh(page.motor)  # the stops set X = 0 (Motor._net_io_off): show what the drive has now
        if failed:
            detail = "; ".join(f"Node {n}: {', '.join(e)}" for n, e in sorted(failed.items()))
            log.error("emergency stop: stop not confirmed", detail=detail)
            show = messagebox.showerror if failed.keys() & cia402 else self.error
            show(T("緊急停止"), T("停止命令沒有確認，請立即切斷馬達電源！\n（{e}）", e=detail))

    def control_holder(self, m=None, *, own: bool = True) -> Holder | None:
        """The window that controls motor m (default: the current axis) right now. Mini-Master last: a run it
        started on m that the SDK still has on (any axis); own=False leaves Mini-Master out (it asks)."""
        m = m or self.motor
        if m is None:
            return None
        mine = self.minimaster.holds(m) if own else None
        if (m is self.motor and self.mit.active()) or self.mit_group.page.holds(m) or mine is Holder.MIT:
            return Holder.MIT
        if self.netio.page.sending_to(m):
            return Holder.NET_IO
        if (
            m is self.motor
            and self.cia402.active()
            and (m.node, RunKind.CIA402) not in {*self.minimaster.held, *self.minimaster.pending}
        ):
            return Holder.CIA402
        for window, holder in (
            (self.md_window, Holder.MULTI_DRIVE),
            (self.md_lite_window, Holder.MULTI_DRIVE_LITE),
        ):
            if m.node in window.page.driven or m.node in window.page.queued:
                return holder
        return mine

    def refuse_beside_minimaster(self, title: str, *, box: bool = True) -> bool:
        """Any node: Mini-Master refuses motion beside another control path, so none opens beside it."""
        if not self.minimaster.drives():
            return False
        text = T("Mini-Master 送出的指令讓馬達運轉中或還在送出：請按 ■ 緊急停止 (Esc)。")
        if box:
            self.warn(title, text)
        else:
            self.note(f"{title}：{text}", theme.DANGER)
        return True

    def refuse_while_controlled(self, title: str, m=None, *, mit_only: bool = False) -> bool:
        """True, with a box, when motor m is under control: a parameter write makes MIT stop sending (the
        watchdog then sends FD and a held load drops), and Configure or a 01-11 write changes the mode."""
        holder = self.control_holder(m)
        if not holder or (mit_only and holder is not Holder.MIT):
            return False
        w = holder.value
        log.info("refused while controlled", what=title, holder=w)  # bench 2026-11-16: left no trace
        if holder is Holder.MINI_MASTER and self.refuse_beside_minimaster(title):
            return True
        self.warn(title, T("{w} 控制中：請先停止（Disable、Disable Voltage 或關閉該視窗）再執行。", w=w))
        return True

    def still_free_after_confirm(self, title: str, m, gen: int, *, mit_only: bool = False) -> bool:
        return self.stop_gen == gen and not self.refuse_while_controlled(title, m, mit_only=mit_only)

    def _quit(self):
        self.after_cancel(self._config_job)
        self.save()
        if self.controller is not None:
            free_failed = self._emergency_stop()
            controller = self.controller
            if not controller.can_frames:
                free_failed.extend(self.minimaster.free_after_broadcast(controller.transport))
            self.controller = None
            try:
                controller.close()
            except Exception:
                pass
            if free_failed:
                self.minimaster.report_free_failed(free_failed)
        self.destroy()
