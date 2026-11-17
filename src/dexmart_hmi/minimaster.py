"""Mini-Master (A_HMI 工具 → Mini-Master, 迷你上控): on CAN, a bus monitor that can send a few raw frames.

User decision 2026-11-11: every frame on the bus is shown (Session.tap), frames are typed in cansend form
(603#4000100000000000), and only frames that cannot make a motor run are sent: an SDO upload request
(600h+node, command 40h) and the stops the SDK already sends (MIT FD to a connected node, Multi-Drive / Lite
FREE and ISTOP to a drive whose RPDO prepare() found). Those go through the SDK calls, never as raw bytes, so the
SDK's own state (watchdog, SDO lock, segmented-transfer abort) stays right. The capture is saved in candump -l
form and goes into the diagnostics zip.

On a UART link (user 2026-11-13: A_HMI's UART moved in) it is A_HMI's Mini-Master: hex bytes typed with spaces,
the CRC (RTU) or ':' LRC CR LF (ASCII) added when 加檢查碼 is on, sent and received bytes shown in decimal
(or the reply as characters). Only a read (FC3) and a Multi-Drive / Lite broadcast whose every row is a stop
are sent, the same rule as on CAN; A_HMI sends anything.

Command list (A_HMI's .CL file, Mini_Master.h): `CMD <frame as typed>` and `DELAY <ms>` lines, run in order,
again from the top with 循環. Every CMD is checked against the rules above before the first one goes out, and
the run stops at the first frame that fails (A_HMI checks nothing and never stops)."""

import collections
import re
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from dexmart import mit, modbus, sdo
from dexmart import multidrive as md
from dexmart.frame import Frame
from dexmart.pdo import default_cob_id

from . import theme
from .i18n import T
from .worker import describe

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


def plan(controller, frame: Frame):
    """(is_stop, what, call) for a frame this window may send; ValueError naming why not otherwise."""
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

        return False, T("SDO 讀取 Node {n}", n=node), read
    motors = controller.motors
    if frame.data == mit.EXIT_MOTOR_MODE:
        m = motors.get(frame.can_id)
        if m is not None and m.mit_capable:
            return True, T("MIT FD（Node {n}）", n=frame.can_id), m.disable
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
                        return True, what, (lambda c=call, e=echo: c(echo=e))
    raise ValueError(
        T(
            "只能送 SDO 讀取請求（600h+Node，第一個位元組 40）、MIT FD，以及已準備的 Multi-Drive／Lite FREE、ISTOP。"
            "其他幀可能讓馬達運轉，不送出。"
        )
    )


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
        self._script = None  # steps of the command list that is running
        self._at = 0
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
        script_bar = ttk.Frame(outer)
        script_bar.pack(fill="x", pady=(6, 0))
        self.run_button = ttk.Button(script_bar, text=T("執行指令清單…"), command=self.run_dialog)
        self.run_button.pack(side="left")
        self.cycle = tk.BooleanVar(value=False)
        ttk.Checkbutton(script_bar, text=T("循環"), variable=self.cycle).pack(side="left", padx=(12, 0))
        self.stop_button = ttk.Button(script_bar, text=T("停止執行"), command=self.stop_script)
        self.stop_button.pack(side="left", padx=(12, 0))
        self.stop_button.state(["disabled"])
        self.text = tk.Text(outer, height=24, width=70, state="disabled", font="TkFixedFont")
        self.text.pack(fill="both", expand=True, pady=(8, 0))
        self.status = ttk.Label(outer, text="", style="Muted.TLabel")
        self.status.pack(anchor="w", pady=(4, 0))
        self._layout()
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
            self.hint.configure(text=T("16 進位位元組，以空白分開，例如 11 03 80 00 00 05。只送讀取與停止。"))
            self.uart_bar.pack(fill="x", pady=(4, 0), before=self.text)
            self.listen_box.state(["disabled"])
        else:
            self.hint.configure(
                text=T(
                    "cansend 格式，例如 603#4000100000000000。只送不會讓馬達運轉的幀：SDO 讀取、FD、FREE／ISTOP。"
                )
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
        if then is None:
            messagebox.showerror("Mini-Master", text, parent=self)
        else:
            then(text)

    def send_frame(self, text=None, then=None):
        """Sends the typed frame, or text for a command list: then(None) when it is done, then(why) when it
        was not sent or failed (no box)."""
        controller = self.app.controller
        if controller is None:
            if then is None:
                messagebox.showwarning(T("未連線"), T("請先連線"), parent=self)
            else:
                then(T("請先連線"))
            return
        if text is None:
            text = self.entry.get()
        if self.uart:
            self._send_uart(controller, text, then)
            return
        try:
            frame = parse_cansend(text)
            stop, what, call = plan(controller, frame)
        except ValueError as exc:
            return self._fail(str(exc), then)
        if stop:
            try:
                call()  # stops go out now, on this thread, like the emergency stop
            except Exception as exc:  # a full TX queue or BUS-OFF: a command list must hear of it
                return self._fail(f"{what}\n\n{describe(exc)}", then)
            self.status.configure(text=T("已送出：{w}", w=what))
            if then is not None:
                then(None)
            return

        def done(result):
            if not self.winfo_exists():  # language rebuild while the job ran
                return
            if isinstance(result, BaseException):
                return self._fail(f"{what}\n\n{describe(result)}", then)
            self.status.configure(text=T("{w}：回覆 {r}", w=what, r=result.hex(" ").upper()))
            if then is not None:
                then(None)

        self.app.worker.submit(call, done, done)

    def _send_uart(self, controller, text, then=None):
        transport = controller.transport
        try:
            frame, body = parse_uart(text, self.add_check.get(), transport.ascii)
            what = plan_uart(body)
        except ValueError as exc:
            return self._fail(str(exc), then)

        def done(result):
            if not self.winfo_exists():  # language rebuild while the job ran
                return
            if isinstance(result, BaseException):
                return self._fail(f"{what}\n\n{describe(result)}", then)
            stamp = time.strftime("%H:%M:%S")
            shown = (
                result.decode("ascii", errors="replace").strip()
                if self.as_chars.get()
                else " ".join(f"{b:02X}" for b in result)
            )
            self._append(
                [
                    f"{stamp}  TX  " + " ".join(f"{b:02X}" for b in frame),
                    f"{stamp}  RX  {shown or T('無回應')}",
                ]
            )
            self.status.configure(text=what)
            if then is not None:
                then(None)

        if body[0] == modbus.BROADCAST:  # a stop: now, on this thread, never behind the worker queue
            try:
                done(transport.send_raw(frame, listen=0.02))
            except Exception as exc:
                done(exc)
            return
        self.app.worker.submit(lambda: transport.send_raw(frame), done, done)

    # ---------------------------------------------------------------- command list
    def run_dialog(self):
        path = filedialog.askopenfilename(
            parent=self, title=T("執行指令清單…"), filetypes=[("Command List", "*.CL *.cl"), ("*", "*")]
        )
        if path:
            self.run_script(path)

    def run_script(self, path) -> None:
        """Checks the whole file against the send rules, then runs it; nothing goes out when a line fails."""
        controller = self.app.controller
        if controller is None:
            messagebox.showwarning(T("未連線"), T("請先連線"), parent=self)
            return
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                steps = parse_command_list(f.read())
        except (OSError, ValueError) as exc:
            messagebox.showerror(
                "Mini-Master", str(exc) if isinstance(exc, ValueError) else describe(exc), parent=self
            )
            return
        for n, kind, value in steps:
            if kind != "CMD":
                continue
            try:
                if self.uart:
                    plan_uart(parse_uart(value, self.add_check.get(), controller.transport.ascii)[1])
                else:
                    plan(controller, parse_cansend(value))
            except ValueError as exc:
                messagebox.showerror("Mini-Master", T("第 {n} 行：{e}", n=n, e=exc), parent=self)
                return
        self._set_script(steps)
        self._step(steps)

    def stop_script(self) -> None:
        self._set_script(None)

    def _set_script(self, steps) -> None:
        self._script, self._at = steps, 0
        self.run_button.state(["disabled" if steps else "!disabled"])
        self.stop_button.state(["!disabled" if steps else "disabled"])

    def _step(self, steps, error=None) -> None:
        if steps is not self._script:  # stopped, or another list runs now
            return
        if error is not None:
            line = steps[self._at - 1][0]
            self._set_script(None)
            messagebox.showerror(
                "Mini-Master", T("指令清單停在第 {n} 行。", n=line) + f"\n\n{error}", parent=self
            )
            return
        if self._at >= len(steps):
            if not self.cycle.get():
                self._set_script(None)
                return
            self._at = 0
        _line, kind, value = steps[self._at]
        self._at += 1
        if kind == "DELAY":
            self.after(value, self._step, steps)
        else:  # the next line from the event loop: a list of stops must not hold the window
            self.send_frame(value, lambda err: self.after(1, self._step, steps, err))

    # ---------------------------------------------------------------- window
    def show(self):
        self.deiconify()
        self.lift()
        theme.keep_content_size(self)
        self._tap_changed()

    def _close(self):
        self.stop_script()
        self.withdraw()
        self._tap_changed()

    def on_connected(self, motor):
        self._layout()
        self._tap_changed()

    def on_disconnected(self):
        self.stop_script()
        self._layout()
        self._tap_changed()

    def destroy(self):  # language rebuild: the session must not keep calling into a dead window
        if self._session is not None and self._session.tap == self._on_frame:
            self._session.tap = None
        self._session = None
        super().destroy()
