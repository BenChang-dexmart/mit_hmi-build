"""Mini-Master listener mode: the HMI records the bus and transmits nothing.

`App.listen` (one ListenMode, made in App.__init__ before the windows) owns the mode. The Mini-Master window
only shows it: a language change destroys the window and its close button hides it, the recording outlives
both. Everything here runs on the Tk thread; the adapter is opened and closed by `dexmart.listen.Capture` on
its own thread, started and stopped through `App.worker` so it queues behind a disconnect's Controller.close.

While the state is not Off, `App.controller` is None (start() requires it, connect() refuses), so every page,
window and poller is in its normal not-connected state and has no Session to reach the bus through.
"""

import shutil
import time
from dataclasses import dataclass
from pathlib import Path

from dexmart.busrecord import BusRecord, FrameKind, error_text
from dexmart.listen import Capture, Drained, ListenRefused, ListenSpec, Refusal

from . import detect, log, search, theme
from .i18n import T
from .worker import READY, JobCancelled, describe

ZIP_MAX = 100 * 1024 * 1024  # a capture larger than this is named in the diagnostics zip, not copied into it
RELEASE_WAIT = 0.2  # s the Tk thread waits for a capture that failed to open; longer waits are polled
QUIT_WAIT = 2.0  # s quit waits for the adapter and the file to be released


@dataclass(frozen=True)
class Off:
    pass


@dataclass(frozen=True)
class Opening:  # the worker has the open job; the adapter counts as taken from the tick on
    capture: Capture


@dataclass(frozen=True)
class On:
    capture: Capture


@dataclass(frozen=True)
class Closing:  # the adapter counts as taken until the capture's thread has ended
    capture: Capture


State = Off | Opening | On | Closing


class _Quiet:
    """A worker callback after which Worker._pump leaves the main status bar alone: a listener job is not a
    result of the connected link."""

    quiet = True

    def __init__(self, callback):
        self._callback = callback

    def __call__(self, result) -> None:
        self._callback(result)


def capture_dir() -> Path:
    """Next to settings.json and logs/. The HMI never deletes a capture."""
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
        self._last: Capture | None = None  # the capture that ended last, for the diagnostics zip
        self._job: str | None = None

    @property
    def holds_adapter(self) -> bool:
        """Read by App.adapter_taken, the one gate of connect, search and the settings dialog."""
        return not isinstance(self.state, Off)

    def link_status(self) -> tuple[str, str] | None:
        """What the main status bar shows in place of "not connected"."""
        return (T("純監聽中"), theme.WARN) if self.holds_adapter else None

    def _box_parent(self):
        """The Mini-Master window, or None (the main window) while it is hidden: the recording outlives it."""
        window = self.app.minimaster
        return None if window.state() == "withdrawn" else window

    def refuses(self, title: str) -> bool:
        """True, with a box, while the listener holds the adapter. The settings dialog lists the channels (a
        libusb handle on every gs_usb adapter) and can search."""
        if self.holds_adapter:
            self.app.warn(title, T("純監聽中，請先取消 Mini-Master 的「純監聽」。"))
        return self.holds_adapter

    def refusal(self) -> str | None:
        """Why the box cannot be ticked now. Checked by start() in the Tk callback that sets Opening."""
        from .app import ConnectDialog  # app.py imports this module

        app = self.app
        if app.controller is not None or app._connecting:
            return T("請先中斷連線，再勾選「純監聽」。")
        # the dialog may be searching on its own thread, and it edits the settings start() takes a copy of
        if any(isinstance(child, ConnectDialog) for child in app.winfo_children()):
            return T("請先關閉「連線設定」視窗。")
        if app.settings["backend"] in search.UART_BACKENDS:
            return T("UART 連線不能純監聽。")
        return None

    def set(self, on: bool) -> None:
        """The 純監聽 box."""
        if on:
            self.start()
        else:
            self.stop()

    def start(self) -> None:
        app = self.app
        why = None if self.holds_adapter else self.refusal()
        if self.holds_adapter or why:
            self.sync()  # the box goes back to what the state is
            if why:
                app.warn("Mini-Master", why, parent=self._box_parent())
            return
        backend = str(app.settings["backend"])
        channel = detect.normalize_channel(backend, str(app.settings["channel"]))
        # made here, not on the worker: quit can then always reach it and close it
        capture = Capture(ListenSpec(backend, channel, int(app.settings["bitrate"])), capture_dir())
        self._set(Opening(capture))
        app.worker.submit(capture.open, _Quiet(self._opened), _Quiet(self._opened))

    def _opened(self, result) -> None:
        state = self.state
        if not isinstance(state, Opening):
            return  # quit closed it first
        capture = state.capture
        if isinstance(result, JobCancelled):  # Esc dropped the queued job: the adapter was never touched
            self._set(Off())
            return
        if not isinstance(result, BaseException):
            log.info("listen", file=str(capture.file), channel=capture.log_channel, bitrate=capture.bitrate)
            self._set(On(capture))
            self._tick()
            return
        log.info("listen", error=f"{type(result).__name__}: {result}")
        if capture.close(RELEASE_WAIT):
            self._set(Off())
        else:  # an open that timed out may still hold the adapter
            self._set(Closing(capture))
            self._tick()
        text = refusal_text(result) if isinstance(result, ListenRefused) else describe(result)
        # after the worker's pump: a box opened inside it would hold back the results behind this one
        app = self.app
        app.after(0, lambda: app.error("Mini-Master", text, parent=self._box_parent()))

    def stop(self) -> None:
        state = self.state
        if not isinstance(state, On):
            self.sync()
            return
        self._set(Closing(state.capture))
        # keep: Esc cannot drop a close, as for Controller.close
        self.app.worker.submit(state.capture.close, _Quiet(self._closed), _Quiet(self._closed), keep=True)

    def _closed(self, _result) -> None:
        self._tick()  # ends the mode once the thread is gone; until then the adapter stays taken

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
        # the next poll is scheduled before the widgets are touched: a failing widget must not end the polling
        if not drained.ended:
            self._job = app.after(self.POLL_MS, self._tick)
        self._show(capture, drained)
        if drained.ended:
            self._end(capture, drained.failure)

    def _show(self, capture: Capture, drained: Drained) -> None:
        window = self.app.minimaster  # looked up each time: a language change made a new one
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
        """App._quit: in every state, any number of times. A queued open job then finds the capture closed
        and touches nothing."""
        state = self.state
        if isinstance(state, Off):
            return
        if self._job is not None:
            self.app.after_cancel(self._job)
            self._job = None
        released = state.capture.close(QUIT_WAIT)
        log.info("listen ended", file=str(state.capture.file), frames=state.capture.total, released=released)
        self._last = state.capture
        self.state = Off()

    def _set(self, state: State) -> None:
        self.state = state
        app = self.app
        if isinstance(state, Off):
            app.conn_text.configure(text="")
        app._update_buttons()  # the connect button follows App.adapter_taken; it calls sync()
        app._set_status(READY, None)

    def sync(self) -> None:
        """Make the Mini-Master widgets and the main window's connection text say what `state` is. Called by
        App._update_buttons: after a connect, a disconnect, a rebuilt window, and every change of state."""
        app, state = self.app, self.state
        window = app.minimaster
        window.listen_only.set(isinstance(state, (Opening, On)))
        free = app.controller is None and not app._connecting and isinstance(state, (Off, On))
        window.listen_only_box.state(["!disabled" if free else "disabled"])
        for widget in window.send_widgets:
            widget.state(["disabled" if self.holds_adapter else "!disabled"])
        window._go(window.list_state, window.at)  # the command-list buttons
        if isinstance(state, (On, Closing)):
            capture = state.capture
            app.conn_text.configure(text=T("純監聽 {c}　{b} bit/s", c=capture.log_channel, b=capture.bitrate))

    def files(self) -> list[Path]:
        """The capture and its meta file of the running session, else of the last one of this run."""
        capture = self._last if isinstance(self.state, Off) else self.state.capture
        if capture is None:
            return []
        return [file for file in (capture.file, capture.file.with_suffix(".meta.json")) if file.is_file()]

    def zip_into(self, z) -> list[str]:
        """App.export_diagnostics: what Mini-Master recorded goes into the zip; returns lines for info.txt."""
        monitor = self.app.minimaster.log
        if monitor.capture:  # the frames seen while connected, candump -l form
            z.writestr("candump.log", monitor.candump_text())
        lines = []
        for file in self.files():
            size = file.stat().st_size
            lines.append(f"listen {file} {size} bytes{'' if size <= ZIP_MAX else ' (not in this zip)'}")
            if size <= ZIP_MAX:
                z.write(file, f"listen/{file.name}")
        return lines

    def save_copy(self, dest: str) -> None:
        """存檔… while listening: the file as written so far, copied on the worker (it can be large)."""
        if not isinstance(self.state, Off):
            source = self.state.capture.file
            self.app.run(lambda: shutil.copyfile(source, dest), what=T("存檔…"))
