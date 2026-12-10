import shutil
import time
from dataclasses import dataclass
from pathlib import Path

from dexmart.busrecord import BusRecord, FrameKind, error_text
from dexmart.listen import Capture, Drained, ListenRefused, ListenSpec, Refusal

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


State = Off | Opening | On | Closing


class _Quiet:
    quiet = True

    def __init__(self, callback):
        self._callback = callback

    def __call__(self, result) -> None:
        self._callback(result)


def capture_dir() -> Path:
    return log.log_dir().parent / "captures"


def screen_line(record: BusRecord) -> str:
    seconds, _, ms = f"{record.t:.3f}".partition(".")
    stamp = f"{time.strftime('%H:%M:%S', time.localtime(int(seconds)))}.{ms}"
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
        Refusal.BITRATE: T("轉接器無法設定這個鮑率"),
        Refusal.DISK: T("無法建立記錄檔，或磁碟空間不足"),
        Refusal.CLOSED: T("純監聽已取消"),
    }[refused.reason]
    return f"{text}\n{refused.detail}" if refused.detail else text


class ListenMode:
    POLL_MS = 200

    def __init__(self, app):
        self.app = app
        self.state: State = Off()
        self._last: Capture | None = None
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
        if app.settings["backend"] in search.UART_BACKENDS:
            return T("UART 連線不能純監聽。")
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
        backend = str(app.settings["backend"])
        channel = detect.normalize_channel(backend, str(app.settings["channel"]))
        capture = Capture(ListenSpec(backend, channel, int(app.settings["bitrate"])), capture_dir())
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
            self._set(Closing(capture))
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
        if not isinstance(state, (On, Closing)):
            return
        capture = state.capture
        drained = capture.drain()
        if not drained.ended:
            self._job = app.after(self.POLL_MS, self._tick)
        self._show(capture, drained)
        if drained.ended:
            self._end(capture, drained.failure)

    def _show(self, capture: Capture, drained: Drained) -> None:
        window = self.app.minimaster
        lines = [screen_line(record) for record in drained.records]
        if drained.skipped:
            lines.insert(0, "… " + T("{n} 幀未顯示", n=drained.skipped))
        if lines:
            window.log.show(lines)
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
        self._last = capture
        self._set(Off())
        app = self.app
        app.minimaster.status.configure(text=T("純監聽已停止　{n} 幀　{f}", n=capture.total, f=capture.file))
        error = "" if failure is None else f"{type(failure).__name__}: {failure}"
        log.info("listen ended", file=str(capture.file), frames=capture.total, lost=capture.lost, error=error)
        if failure is not None:
            more = T("已記錄的內容在 {f}", f=capture.file)
            app.error("Mini-Master", describe(failure, more), parent=self._box_parent())

    def shutdown(self) -> None:
        state = self.state
        if isinstance(state, Off):
            return
        if self._job is not None:
            self.app.after_cancel(self._job)
            self._job = None
        released = state.capture.close(QUIT_WAIT_S)
        log.info("listen ended", file=str(state.capture.file), frames=state.capture.total, released=released)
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
        free = app.controller is None and not app._connecting and isinstance(state, (Off, On))
        window.listen_only_box.state(["!disabled" if free else "disabled"])
        for widget in window.send_widgets:
            widget.state(["disabled" if self.holds_adapter else "!disabled"])
        window._go(window.list_state, window.at)
        if isinstance(state, (On, Closing)):
            capture = state.capture
            app.conn_text.configure(text=T("純監聽 {c}　{b} bit/s", c=capture.log_channel, b=capture.bitrate))

    def files(self) -> list[Path]:
        """The log of the capture that runs, or the log and the sidecar of the last one that stopped. A sidecar
        that appears while a running capture's log is read would describe more than the copy holds."""
        if not isinstance(self.state, Off):
            files = [self.state.capture.file]
        elif self._last is not None:
            files = [self._last.file, self._last.file.with_suffix(".meta.json")]
        else:
            files = []
        return [file for file in files if file.is_file()]

    def zip_into(self, z) -> list[str]:
        monitor = self.app.minimaster.log
        if monitor.capture:
            z.writestr("candump.log", monitor.candump_text())
        lines = []
        for file in self.files():
            size = file.stat().st_size
            lines.append(f"listen {file} {size} bytes{'' if size <= ZIP_MAX_BYTES else ' (not in this zip)'}")
            if size <= ZIP_MAX_BYTES:
                z.write(file, f"listen/{file.name}")
        return lines

    def _shown(self) -> Capture | None:
        """The capture whose frames are the newest in the Mini-Master frame pane: the running one, or the last
        one until the connected monitor records a frame after it."""
        if not isinstance(self.state, Off):
            return self.state.capture
        last, monitor = self._last, self.app.minimaster.log.capture
        if last is None or not last.file.is_file():
            return None
        newer = monitor and monitor[-1][0] > last.file.stat().st_mtime
        return None if newer else last

    def save_copy(self, dest: str) -> bool:
        """Copy the capture file the frame pane shows; False when the pane shows the connected monitor."""
        capture = self._shown()
        if capture is None:
            return False
        source = capture.file
        self.app.run(lambda: shutil.copyfile(source, dest), what=T("存檔…"))
        return True
