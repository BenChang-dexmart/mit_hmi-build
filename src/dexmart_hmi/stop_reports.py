"""Deliver registered stop failures on Tk, including when the next timer will never run."""

import threading
from typing import AbstractSet

from .i18n import T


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
            self.deliver(attempt, cia402)
            page = self.app.netio.page
            if self.app.controller is not None and page.motor in net_io:
                page.refresh(page.motor)

        self.app.after(100, poll)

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
        motors = list(controller.motors.values())
        attempt = self.register(motors)
        cia402 = {m.node for m in motors if m._cia402 is not None}

        def closed(_):
            self.app.after(0, self.deliver, attempt, cia402)
            done()

        self.app.run(lambda: attempt.close(controller), closed, T("中斷連線"), keep=True)

    def finish(self):
        self._show_free()
        failed: dict[int, list[str]] = {}
        for attempt in self.pending:
            for node, errors in attempt.result().items():
                seen = failed.setdefault(node, [])
                seen.extend(e for e in errors if e not in seen)
        self.pending.clear()
        self.app._show_stop_errors(failed, failed.keys())
