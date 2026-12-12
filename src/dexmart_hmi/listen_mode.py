import shutil
import time
from dataclasses import dataclass
from pathlib import Path

from dexmart.busrecord import FrameKind, error_text
from dexmart.listen import Capture, Drained, Ended, ListenRefused, ListenSpec, Record, Refusal, ended_by
from dexmart.serialrecord import SerialRecord

from . import detect, log, search, theme
from .i18n import T
from .worker import READY, JobCancelled, describe

ZIP_MAX_BYTES = 100 * 1024 * 1024
RELEASE_WAIT_S = 0.2
QUIT_WAIT_S = 2.0


@dataclass(frozen=True)
class Off:
    pass


@dataclass(frozen=True)
class Opening:
    capture: Capture


@dataclass(frozen=True)
class On:
    capture: Capture


@dataclass(frozen=True)
class Closing:
    capture: Capture


@dataclass(frozen=True)
class ReleasingFailedOpen:
    capture: Capture


State = Off | Opening | On | Closing | ReleasingFailedOpen


class _Quiet:
    quiet = True

    def __init__(self, callback):
        self._callback = callback

    def __call__(self, result) -> None:
        self._callback(result)


def capture_dir() -> Path:
    return log.log_dir().parent / "captures"


def listen_spec(settings) -> ListenSpec:
    backend = str(settings["backend"])
    channel = detect.normalize_channel(backend, str(settings["channel"]))
    if backend in search.UART_BACKENDS:
        line = int(settings["bytesize"]), str(settings["parity"]), int(settings["stopbits"])
        return ListenSpec(backend, channel, int(settings["baud"]), line)
    return ListenSpec(backend, channel, int(settings["bitrate"]))


def screen_line(record: Record) -> str:
    seconds, _, ms = f"{record.t:.3f}".partition(".")
    stamp = f"{time.strftime('%H:%M:%S', time.localtime(int(seconds)))}.{ms}"
    if isinstance(record, SerialRecord):
        return f"{stamp}  {'RTU' if record.framed else 'RAW'}  {record.data.hex(' ').upper()}"
    if record.kind is FrameKind.ERROR:
        return f"{stamp}  ERR  {error_text(record)}"
    ident = f"{record.can_id:08X}" if record.extended else f"{record.can_id:03X}"
    body = f"R{record.dlc}" if record.kind is FrameKind.REMOTE else record.data.hex(" ").upper()
    return f"{stamp}  RX  {ident}#{body}"


def refusal_text(refused: ListenRefused) -> str:
    text = {
        Refusal.BACKEND: T("這種連線介面不能純監聽"),
        Refusal.PLATFORM: T("gs_usb 介面的純監聽只支援 Windows；Linux 請改用 gs_usb（SocketCAN）介面"),
        Refusal.NO_ADAPTER: T("找不到 gs_usb 轉接器"),
        Refusal.NO_LISTEN_ONLY: T("轉接器不支援硬體純監聽（listen-only），沒有開始監聽"),
        Refusal.LINK_NOT_LISTEN_ONLY: T("CAN 介面不是 listen-only 模式，沒有開始監聽。請在終端機執行："),
        Refusal.LINK_UNREADABLE: T("讀不到 CAN 介面的模式，沒有開始監聽"),
        Refusal.LINK_FD: T("CAN 介面開啟了 CAN FD，純監聽只錄傳統 CAN，沒有開始監聽。請在終端機執行："),
        Refusal.BITRATE: T("轉接器無法設定這個鮑率"),
        Refusal.DISK: T("無法建立記錄檔，或磁碟空間不足"),
        Refusal.CLOSED: T("純監聽已取消"),
    }[refused.reason]
    return f"{text}\n{refused.detail}" if refused.detail else text


def ended_text(ended: Ended) -> str:
    return {
        Ended.CLOSED: T("已取消勾選"),
        Ended.LINK_DOWN: T("CAN 介面已關閉"),
        Ended.READ_ERROR: T("轉接器讀取失敗"),
        Ended.WRITE_ERROR: T("記錄檔寫入失敗"),
    }[ended]


def _log_ended(capture: Capture, reason: str, **more) -> None:
    log.info(
        "listen ended",
        reason=reason,
        file=str(capture.file),
        frames=capture.total,
        bytes=capture.size,
        lost=capture.lost,
        **more,
    )


class ListenMode:
    POLL_MS = 200

    def __init__(self, app):
        self.app = app
        self.state: State = Off()
        self._last: Path | None = None
        self._job: str | None = None

    @property
    def holds_adapter(self) -> bool:
        return not isinstance(self.state, Off)

    def link_status(self) -> tuple[str, str] | None:
        state = self.state
        if isinstance(state, Off):
            return None
        if isinstance(state, On):
            return T("純監聽中"), theme.WARN
        return T("純監聽開啟中") if isinstance(state, Opening) else T("純監聽關閉中"), theme.WARN

    def _box_parent(self):
        window = self.app.minimaster
        return None if window.state() == "withdrawn" else window

    def refuses(self, title: str) -> bool:
        if self.holds_adapter:
            self.app.warn(title, T("純監聽中，請先取消 Mini-Master 的「純監聽」。"))
        return self.holds_adapter

    def refusal(self) -> str | None:
        from .app import ConnectDialog

        app = self.app
        if app.controller is not None or app._connecting:
            return T("請先中斷連線，再勾選「純監聽」。")
        if any(isinstance(child, ConnectDialog) for child in app.winfo_children()):
            return T("請先關閉「連線設定」視窗。")
        if app.settings["backend"] in search.UART_BACKENDS and app.settings["protocol"] != "rtu":
            return T("純監聽不支援 Modbus ASCII。")
        # A disconnect's Controller.close restarts the adapter in normal mode on the worker. The listen-only
        # open is never queued behind it: Esc (Worker.clear) takes a kept job out and puts it back, which can
        # move it behind a job the worker took meanwhile.
        if not app.worker.idle():
            return T("正在中斷連線，請稍候再勾選「純監聽」。")
        return None

    def set(self, on: bool) -> None:
        if on:
            self.start()
        else:
            self.stop()

    def start(self) -> None:
        app = self.app
        if self.holds_adapter:
            self.sync()
            return
        why = self.refusal()
        if why:
            self.sync()
            app.warn("Mini-Master", why, parent=self._box_parent())
            return
        capture = Capture(listen_spec(app.settings), capture_dir())
        self._set(Opening(capture))
        app.worker.submit(capture.open, _Quiet(self._opened), _Quiet(self._opened))

    def _opened(self, result) -> None:
        state = self.state
        if not isinstance(state, Opening):
            return
        capture = state.capture
        if isinstance(result, JobCancelled):
            self._set(Off())
            return
        if not isinstance(result, BaseException):
            log.info("listen", file=str(capture.file), channel=capture.log_channel, bitrate=capture.bitrate)
            self._set(On(capture))
            self._tick()
            return
        log.info("listen", error=f"{type(result).__name__}: {result}")
        if capture.close(RELEASE_WAIT_S):
            self._set(Off())
        else:
            self._set(ReleasingFailedOpen(capture))
            self._tick()
        text = refusal_text(result) if isinstance(result, ListenRefused) else describe(result)
        app = self.app
        app.after(0, lambda: app.error("Mini-Master", text, parent=self._box_parent()))

    def stop(self) -> None:
        state = self.state
        if not isinstance(state, On):
            self.sync()
            return
        self._set(Closing(state.capture))
        self.app.worker.submit(state.capture.close, _Quiet(self._closed), _Quiet(self._closed), keep=True)

    def _closed(self, _result) -> None:
        self._tick()

    def _tick(self) -> None:
        app = self.app
        if self._job is not None:
            app.after_cancel(self._job)
            self._job = None
        state = self.state
        if not isinstance(state, (On, Closing, ReleasingFailedOpen)):
            return
        capture = state.capture
        drained = capture.drain()
        if not drained.ended:
            self._job = app.after(self.POLL_MS, self._tick)
        if isinstance(state, ReleasingFailedOpen):
            if drained.ended:
                self._set(Off())
            return
        self._show(capture, drained)
        if drained.ended:
            self._end(capture, drained.failure)

    def _show(self, capture: Capture, drained: Drained) -> None:
        window = self.app.minimaster
        lines = [screen_line(record) for record in drained.records]
        if drained.skipped:
            lines.insert(0, "… " + T("{n} 幀未顯示", n=drained.skipped))
        if lines:
            window.log.show(lines, capture.file)
        text = T(
            "純監聽 {c}　{b} bit/s　{n} 幀　{f}",
            c=capture.log_channel,
            b=capture.bitrate,
            n=drained.total,
            f=capture.file,
        )
        if capture.lost:
            text += "　" + T("溢位 {n} 次", n=capture.lost)
        window.status.configure(text=text)

    def _end(self, capture: Capture, failure: BaseException | None) -> None:
        self._last = capture.file
        self._set(Off())
        ended = ended_by(failure)
        why = ended_text(ended)
        if failure is None:
            _log_ended(capture, "closed by user", error="")
        else:
            _log_ended(capture, ended.value, error=f"{type(failure).__name__}: {failure}")
            why += f"（{failure}）"
        app = self.app
        text = T("純監聽已停止：{why}　{n} 幀　{f}", why=why, n=capture.total, f=capture.file)
        app.minimaster.status.configure(text=text)
        if failure is not None:
            app.note(f"Mini-Master：{text}", theme.DANGER)

    def shutdown(self) -> None:
        state = self.state
        if isinstance(state, Off):
            return
        if self._job is not None:
            self.app.after_cancel(self._job)
            self._job = None
        released = state.capture.close(QUIT_WAIT_S)
        _log_ended(state.capture, "quit", released=released)
        self.state = Off()

    def _set(self, state: State) -> None:
        self.state = state
        app = self.app
        if isinstance(state, Off):
            app.conn_text.configure(text="")
        app._update_buttons()
        app._set_status(READY, None)

    def sync(self) -> None:
        app, state = self.app, self.state
        window = app.minimaster
        window.listen_only.set(isinstance(state, (Opening, On)))
        linked = app.controller is not None or app._connecting
        if linked:
            # A capture file is only touched while nothing is connected: copying one on the bus worker
            # would hold a stop word or the disconnect behind it.
            window.log.shown_listen_file = None
        free = not linked and isinstance(state, (Off, On))
        window.listen_only_box.state(["!disabled" if free else "disabled"])
        for widget in window.send_widgets:
            widget.state(["disabled" if self.holds_adapter else "!disabled"])
        window._go(window.list_state, window.at)
        if isinstance(state, (On, Closing)):
            capture = state.capture
            app.conn_text.configure(text=T("純監聽 {c}　{b} bit/s", c=capture.log_channel, b=capture.bitrate))

    def recording(self) -> Path | None:
        state = self.state
        recorded_now = state.capture.file if isinstance(state, (On, Closing)) else None
        file = recorded_now or self._last
        return file if file is not None and file.is_file() else None

    def zip_into(self, z) -> list[str]:
        monitor = self.app.minimaster.log
        if monitor.capture:
            z.writestr("candump.log", monitor.candump_text())
        if self.app.controller is not None:
            # Zipping up to ZIP_MAX_BYTES here, on the Tk thread, would hold Esc. The HMI log names the file.
            return []
        file = self.recording()
        if file is None:
            return []
        size = file.stat().st_size
        if size > ZIP_MAX_BYTES:
            return [f"listen {file} {size} bytes (not in this zip)"]
        z.write(file, f"listen/{file.name}")
        return [f"listen {file} {size} bytes"]

    def save_copy(self, dest: str) -> bool:
        """Copy the listen-only capture file the frame pane shows; False when it shows none."""
        source = self.app.minimaster.log.shown_listen_file
        if source is None:
            return False
        self.app.run(lambda: shutil.copyfile(source, dest), what=T("存檔…"))
        return True
