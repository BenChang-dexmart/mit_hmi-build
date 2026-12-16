"""Run SDK calls off the Tk thread. Results come back on the Tk thread through root.after polling."""

import logging
import queue
import sys
import threading
import time

from dexmart.errors import (
    ConfigError,
    SafetyError,
    SdoAbortError,
    SdoProtocolError,
    SdoTimeoutError,
    SessionClosedError,
    StaleStateError,
    StopNotSentError,
    TransportError,
)

from .i18n import T

# Status bar texts, after A_HMI (manual p.4); CAN has no LRC/CRC, so "Frame Error" means an SDO protocol error.
READY, FINE, TIME_OUT, CMD_DENY, FRAME_ERROR, LINK_ERROR, REFUSED, ERROR, CANCELLED = (
    "Ready",
    "Fine",
    "Time Out",
    "CMD Deny",
    "Frame Error",
    "Link Error",
    "Refused",
    "Error",
    "Cancelled",
)


class JobCancelled(Exception):
    """A queued job was dropped by the emergency stop; its error callback gets this so UI state resets."""


def classify(exc: BaseException | None) -> str:
    if exc is None:
        return FINE
    if isinstance(exc, JobCancelled):
        return CANCELLED
    if isinstance(exc, SdoTimeoutError):
        return TIME_OUT
    if isinstance(exc, SdoAbortError):
        return CMD_DENY
    if isinstance(exc, SdoProtocolError):
        return FRAME_ERROR
    if isinstance(exc, (TransportError, SessionClosedError, OSError)):
        return LINK_ERROR
    if isinstance(exc, (SafetyError, ConfigError)):
        return REFUSED
    return ERROR


def _explain(exc: BaseException) -> tuple[str, str]:
    """(what happened, what to do) in the interface language; the SDK's own text is added by the callers."""
    text = str(exc)
    if isinstance(exc, StopNotSentError):  # first: its text may quote a write whose result is unknown
        return T("停止命令沒有送出，馬達可能仍在運轉"), T("請立即切斷馬達電源！")
    if "result unknown" in text:
        return (
            T("先前一次寫入的結果不明，這次寫入已被拒絕")
            if isinstance(exc, SafetyError)
            else T("寫入結果不明，請勿重試"),
            T("請按 ✖ 再按 ✔ 重新連線，並重新讀取參數確認。"),
        )
    if "no velocity cap" in text:
        return T("沒有速度上限：驅動器的 607Fh（最大輪廓速度）是 0 或讀不到"), ""
    if "exceeds the drive's 607Fh" in text:
        return T("速度超過驅動器的 607Fh（最大輪廓速度）"), ""
    if "exceeds the limit" in text:
        return T("速度超過設定的速度上限"), ""
    if text.startswith("CSP target") and "is more than" in text:
        return T("CSP 目標位置與上一個目標相差太多（超過速度上限 × 10 ms）"), ""
    if text.startswith("Modbus slave") and "no answer" in text:  # UART: nothing came back at all
        return (
            T("驅動器沒有回應"),
            T(
                "請檢查驅動器電源、RS-485 線（A／B）、序列埠、站號、鮑率與通訊協議（RTU／ASCII 與 8N1 等設定要與驅動器相同）。"
            ),
        )
    if isinstance(exc, StaleStateError) and "MIT feedback" in text:  # Motor.wait_state / fresh_state
        return (  # a drive that runs another 01-11 mode does not answer Enter Motor Mode (bench 2026-11-19)
            T("驅動器沒有回傳 MIT 回授"),
            T("請檢查馬達電源與 CAN 線；01-11 改成 6 之後要重新上電，驅動器才會進入 MIT 模式。"),
        )
    return {
        TIME_OUT: (T("驅動器沒有回應"), T("請檢查馬達電源、CAN 線、Node 與傳輸速率。")),
        CMD_DENY: (T("驅動器拒絕這個指令"), ""),
        FRAME_ERROR: (T("收到的資料格式不對"), T("可能有另一個程式同時在跟這顆驅動器通訊。")),
        LINK_ERROR: (T("轉接器或 CAN 介面出錯"), T("請按 ✖ 中斷連線，檢查轉接器後再按 ✔。")),
        REFUSED: (T("安全檢查拒絕了這個操作"), ""),
        CANCELLED: (T("已按停止，未執行"), ""),
    }.get(classify(exc), (T("發生未預期的錯誤"), T("請用 幫助 → 匯出診斷包… 回報。")))


def describe(exc: BaseException, more: str = "") -> str:
    """Text for an error box: what happened and what to do (and `more`, a line the caller knows), then the
    SDK's own message for support."""
    what, hint = _explain(exc)
    if more:
        hint = f"{hint}\n{more}"
    return f"{what}。{hint}\n\n{type(exc).__name__}: {exc}"


def brief(exc: BaseException) -> str:
    """One line for a status bar or a list row."""
    return f"{_explain(exc)[0]}（{exc}）"


class Worker:
    """One background thread runs jobs in order, so SDK calls never block the window."""

    PUMP_MS, PUMP_IDLE_MS = 5, 30  # a result waits at most 5 ms while jobs run; an idle pump wakes rarely

    def __init__(self, root, on_status):
        self._root = root
        self._on_status = on_status
        self._jobs: queue.Queue = queue.Queue()
        self._results: queue.Queue = queue.Queue()
        self._undelivered = 0  # jobs submitted whose result the pump has not handed back yet
        self.reset_pending = False
        self._closing = False
        self._count = threading.Lock()
        self._thread = threading.Thread(target=self._run, name="hmi-worker", daemon=True)
        self._thread.start()
        self._idle_timer = self._root.after(self.PUMP_IDLE_MS, self._pump)

    def submit(self, fn, done=None, error=None, *, keep: bool = False, discard=None) -> None:
        """Keep cleanup jobs across cancellation. discard releases unclaimed results without Tk."""
        with self._count:
            self.check_open()
            self._undelivered += 1
            if self.reset_pending and not keep:
                self._results.put((error, None, JobCancelled("Reset Drive"), None))
            else:
                self._jobs.put((fn, done, error, keep, discard))
        if self._idle_timer is not None and threading.current_thread() is threading.main_thread():
            self._root.after_cancel(self._idle_timer)  # Tk calls only from its own thread
            self._idle_timer = None
            self._root.after(self.PUMP_MS, self._pump)

    def check_open(self) -> None:
        """A running job can abandon the remaining steps after the user quits."""
        if self._closing:
            raise JobCancelled("worker closing")

    def busy(self) -> bool:
        return not self._jobs.empty()

    def idle(self) -> bool:
        """No job is queued or running, and every result has been handed back on the Tk thread."""
        with self._count:
            return self._undelivered == 0

    def clear(self) -> None:
        """Drop queued jobs (emergency stop): a confirmed Enable still waiting must not run afterwards.
        Each dropped job's error callback receives JobCancelled, so pending flags and buttons reset."""
        if self._closing:
            return
        kept = []
        try:
            while True:
                job = self._jobs.get_nowait()
                fn, _, error, keep, _ = job
                if keep:
                    kept.append(job)
                else:
                    self._results.put(
                        (error, None, JobCancelled(f"{getattr(fn, '__qualname__', fn)} dropped"), None)
                    )
        except queue.Empty:
            pass
        for job in kept:
            self._jobs.put(job)

    def shutdown(self) -> None:
        """Called by Tk on exit. Finish in-flight work and retained cleanup without blocking Tk."""
        with self._count:
            if self._closing:
                return
            self._closing = True
            self._jobs.put(None)

    def _run(self) -> None:
        while (job := self._jobs.get()) is not None:
            fn, done, error, keep, discard = job
            if self._closing and not keep:
                with self._count:
                    self._undelivered -= 1
                continue
            try:
                result = fn()
            except BaseException as exc:
                self._results.put((error, None, exc, None))
            else:
                self._results.put((done, result, None, discard))

        # Tk has stopped pumping. This includes results queued before shutdown.
        while True:
            try:
                _, result, _, discard = self._results.get_nowait()
            except queue.Empty:
                return
            self._release(discard, result)
            with self._count:
                self._undelivered -= 1

    @staticmethod
    def _release(discard, result) -> None:
        if discard is not None:
            try:
                discard(result)
            except Exception:
                logging.getLogger(__name__).exception("could not release undelivered job result")

    def _pump(self) -> None:
        self._idle_timer = None  # this call is the timer; a submit now must not start a second pump chain
        try:
            while not self._closing:
                callback, result, exc, discard = self._results.get_nowait()
                with self._count:
                    self._undelivered -= 1
                # one failing call (e.g. a page destroyed by a language switch) must not stop the pump, and a
                # failing status bar must not skip the callback (App.submit_write counts the write down there)
                if not getattr(callback, "quiet", False):  # App.probe of an axis that is not the current one
                    try:
                        self._on_status(classify(exc), exc)
                    except Exception:
                        self._root.report_callback_exception(*sys.exc_info())
                if self._closing:  # a status callback may have closed the window
                    self._release(discard, result)
                elif callback is not None:
                    try:
                        callback(exc if exc is not None else result)
                    except Exception:
                        self._root.report_callback_exception(*sys.exc_info())
        except queue.Empty:
            pass
        finally:
            if not self._closing:
                if self._undelivered:
                    self._root.after(self.PUMP_MS, self._pump)
                else:
                    self._idle_timer = self._root.after(self.PUMP_IDLE_MS, self._pump)


class MitStreamer:
    """Sends the current MIT target at a fixed rate on its own thread. The SDK watchdog sends FD if this
    thread stalls; stop() or an error ends it, and the caller then disables."""

    RATE_RANGE = (20.0, 500.0)  # below 20 Hz the 0.1 s watchdog trips; above 500 Hz the bus saturates

    def __init__(self, motor, rate_hz: float = 200.0):
        if not isinstance(rate_hz, (int, float)) or not self.RATE_RANGE[0] <= rate_hz <= self.RATE_RANGE[1]:
            raise ConfigError(
                f"MIT rate must be {self.RATE_RANGE[0]:g}..{self.RATE_RANGE[1]:g} Hz, not {rate_hz!r}"
            )
        self._motor = motor
        self.rate_hz = rate_hz
        self._period = 1.0 / rate_hz
        self._lock = threading.Lock()
        self._target = (0.0, 0.0, 0.0, 0.0, 0.0)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.error: BaseException | None = None
        self.sent = 0

    def set_target(self, pos, vel, kp, kd, tau) -> None:
        with self._lock:
            self._target = (float(pos), float(vel), float(kp), float(kd), float(tau))

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        """One-shot: a stopped streamer never starts again (create a new one)."""
        if self.running or self._stop.is_set():
            return
        self._epoch = self._motor.stop_count
        self._thread = threading.Thread(target=self._run, name="hmi-mit", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """A stop path sends its FD after this. A thread that start() has created but not yet started is not
        joined (join() would raise); it sees _stop when it starts and sends nothing."""
        self._stop.set()
        t = self._thread
        if t is not None and t.is_alive():
            self._motor.cancel_motion()
        if t is not None and t is not threading.current_thread() and t.is_alive():
            t.join(timeout=1.0)

    def _run(self) -> None:
        def cancelled():
            return self._stop.is_set() or self._motor.stop_count != self._epoch

        next_t = time.monotonic()
        while not self._stop.is_set():
            with self._lock:
                target = self._target
            try:
                self._motor.send_mit(*target, stop=cancelled)
                self.sent += 1
            except BaseException as exc:  # refused (limits, watchdog trip) or link down: stop streaming
                self.error = exc
                return
            next_t += self._period
            delay = next_t - time.monotonic()
            if delay > 0:
                self._stop.wait(delay)
            else:
                next_t = time.monotonic()
