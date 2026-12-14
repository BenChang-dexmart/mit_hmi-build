"""Deliver registered stop failures on Tk, including when the next timer will never run."""

import threading
import time
from typing import AbstractSet

from dexmart.errors import AmbiguousDownloadError, DexmartError

from .i18n import T

_QUIT_TIMEOUT = 3.0


def checked_controlword(motor, action, *args):
    """The SDK can send a best-effort stop after RX loss. Do not log it as confirmed."""
    action(*args)
    if (0x6040, 0) in motor._session.unconfirmed_downloads(motor.node):
        raise AmbiguousDownloadError(f"node {motor.node}: 6040h stop result unknown")


def _status_row(client, index, size, label):
    try:
        data = client.upload(index, 0)
    except DexmartError:
        data = b""
    if len(data) != size:
        return f"{label}  —"
    value = int.from_bytes(data, "little", signed=index == 0x606C)
    return f"{label}  {value}" if index == 0x606C else f"{label}  0x{value:04X}"


class StopAttempt:
    def __init__(self, motors):
        self.nodes = tuple(m.node for m in motors)
        self.failed: dict[int, list[str]] | None = None

    def run(self, action):
        # Publish once. Tk may need a snapshot while a transport call is still in progress.
        failed: dict[int, list[str]] = {}
        try:
            action(failed)
        except Exception as exc:
            for node in self.nodes:
                failed.setdefault(node, []).append(f"{type(exc).__name__}: {exc}")
        self.failed = failed

    def close(self, controller):
        def cleanup(failed):
            try:
                controller.close()
            finally:
                failed.update({n: list(errs) for n, errs in controller.close_errors.items()})

        self.run(cleanup)

    def result(self):
        if self.failed is None:
            return {node: [T("關閉時停止作業尚未完成")] for node in self.nodes}
        return self.failed


class StopReports:
    """Only Tk registers and consumes attempts. A worker only publishes its own result."""

    def __init__(self, app):
        self.app = app
        self.pending: list[StopAttempt] = []
        self.emergency: threading.Thread | None = None
        self.disconnects: set[StopAttempt] = set()
        self.free_errors: list[str] = []

    def register(self, motors):
        attempt = StopAttempt(motors)
        self.pending.append(attempt)
        return attempt

    def start(self, motors, action, net_io, cia402: AbstractSet[int] = frozenset()):
        attempt = self.register(motors)
        thread = threading.Thread(target=attempt.run, args=(action,), name="hmi-estop", daemon=True)
        thread.start()
        self.app.stop_threads = (*self.app.stop_threads, thread)

        def poll():
            if thread.is_alive():
                self.app.after(100, poll)
                return
            self.app.stop_threads = tuple(t for t in self.app.stop_threads if t is not thread)
            controller = self.app.controller
            if controller is not None:
                for m in motors:
                    if m.node in cia402 and controller.motors.get(m.node) is m and not m.cia402().enabled:
                        self.app.minimaster.hand_back_cia402(m.node)
            self.deliver(attempt, cia402)
            page = self.app.netio.page
            if self.app.controller is not None and page.motor in net_io:
                page.refresh(page.motor)

        self.app.after(100, poll)
        return thread

    def inspect(self):
        """Operator-requested observations only. Skip remaining reads when a stop begins."""
        app = self.app
        title = T("停止狀態查詢")
        motor = app.require_motor()
        if motor is None or app.can_only(title) or app.refuse_modal_while_mit(title):
            return
        if app.stopping():
            app.warn(title, T("停止作業進行中，請稍後查詢。"))
            return
        controller, generation = app.controller, app.stop_gen

        def current():
            return (
                not app._quitting
                and app.controller is controller
                and app.motor is motor
                and app.stop_gen == generation
                and not app.stopping()
            )

        def sample():
            client = controller.session.client(motor.node, upload_retries=0)
            rows = []
            for index, size, label in (
                (0x3014, 2, "3014h Net IO X"),
                (0x6041, 2, T("6041h 狀態字")),
                (0x606C, 4, T("606Ch 實際速度")),
            ):
                if not current():
                    return None
                rows.append(_status_row(client, index, size, label))
            pending = controller.session.unconfirmed_downloads(motor.node)
            if pending:
                objects = ", ".join(f"{i:04X}h:{sub:02X}h" for i, sub in pending)
                rows.append(T("本次連線有未確認的寫入（{objects}）", objects=objects))
            return rows

        def show(rows):
            if rows and current():
                app.warn(
                    title,
                    f"Node {motor.node}\n" + "\n".join(rows),
                )

        app.run(sample, show, title)

    def start_emergency(self, controller, motors, net_io, cia402):
        self.emergency = self.start(
            motors, lambda failed: self.run_stops(controller, motors, failed), net_io, cia402
        )

    @staticmethod
    def run_stops(controller, motors, failed: dict) -> None:
        """Side thread of the emergency stop: FD does not stop a drive in CiA 402 or Multi-Drive mode, these
        stops do. A CiA 402 object still enabled afterwards got no reply to its Disable Voltage."""
        failed.update(controller.run_stops(motors))
        for m in motors:
            c = getattr(m, "_cia402", None)
            if c is not None and c.enabled:
                failed.setdefault(m.node, []).append("CiA 402 Disable Voltage not acknowledged")

    def close_now(self, controller):
        cleanup = self._close_job(controller, self.register(controller.motors.values()))
        cleanup()

    def _close_job(self, controller, attempt):
        # Finish this controller's emergency pass before close retries registered stops.
        previous, self.emergency = self.emergency, None

        def cleanup():
            if previous is not None:
                # Keep disconnect ordered, but abandon the retry when quitting.
                while previous.is_alive():
                    previous.join(timeout=_QUIT_TIMEOUT)
                    if previous.is_alive() and self.app._quitting:
                        return
            attempt.close(controller)

        return cleanup

    def queue_free(self, errors):
        self.free_errors.extend(errors)
        if not self.app._quitting:
            self.app.after(0, self._show_free)

    def _show_free(self):
        if self.free_errors:
            errors, self.free_errors = self.free_errors, []
            self.app.minimaster.report_free_failed(list(dict.fromkeys(errors)))

    def deliver(self, attempt, cia402):
        if attempt in self.pending and not self.app._quitting:
            self.pending.remove(attempt)
            self.app._show_stop_errors(attempt.result(), cia402)

    def disconnect(self, controller, done):
        # Esc retains Mini-Master ownership while Disable Voltage remains unconfirmed.
        # Clear the old session's holds before a reconnect can reuse its node numbers.
        self.app.minimaster.held.clear()
        motors = list(controller.motors.values())
        attempt = self.register(motors)
        cia402 = {m.node for m in motors if m._cia402 is not None}

        self.disconnects.add(attempt)

        def closed(_):
            self.disconnects.discard(attempt)
            self.app.after(0, self.deliver, attempt, cia402)
            done()

        self.app.run(self._close_job(controller, attempt), closed, T("中斷連線"), keep=True)

    def finish(self, deadline=None):
        # The worker no longer delivers callbacks. Keep Tk alive for retained closes.
        if deadline is None:
            deadline = time.monotonic() + _QUIT_TIMEOUT
        if time.monotonic() < deadline and any(a.failed is None for a in self.disconnects):
            self.app.withdraw()
            self.app.after(50, self.finish, deadline)
            return

        self._show_free()
        failed: dict[int, list[str]] = {}
        for attempt in self.pending:
            for node, errors in attempt.result().items():
                seen = failed.setdefault(node, [])
                seen.extend(e for e in errors if e not in seen)
        self.pending.clear()
        self.app._show_stop_errors(failed, failed.keys())
        try:
            self.app.destroy()
        finally:
            self.app._quitting = False
