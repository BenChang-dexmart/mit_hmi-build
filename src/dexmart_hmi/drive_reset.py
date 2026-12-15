"""Keep the HMI quiet while the only other CAN participant may be rebooting."""

import time
from tkinter import messagebox

from . import detect, log, theme
from .i18n import T
from .worker import JobCancelled

BOOT_TIMEOUT = 5.0


def _reset(app, controller, motor):
    worker = app.worker

    def check_connection():
        worker.check_open()
        if app.controller is not controller:
            raise JobCancelled("disconnected")

    check_connection()
    before = motor.boot_count
    controller.nmt_reset_node(motor.node, confirm=True)
    started = time.monotonic()
    deadline = time.monotonic() + BOOT_TIMEOUT
    while motor.boot_count == before:
        check_connection()
        if time.monotonic() >= deadline:
            raise TimeoutError(f"Node {motor.node}: no CANopen boot-up")
        time.sleep(0.02)
    check_connection()
    settings = getattr(app, "connected_with", {})
    if settings.get("backend") == "socketcan":
        while time.monotonic() - started < 2.0:
            time.sleep(0.025)
            check_connection()
    controller.session.client(motor.node, upload_retries=0).read_u8(0x1001, 0)
    if settings.get("backend") == "socketcan":
        channel = detect.normalize_channel("socketcan", str(settings["channel"]))
        state = detect.can_state(channel)
        log.info("Reset Drive readback", channel=channel, state=state)
        return state
    return None


def start(app, controller, motor):
    worker = app.worker
    if worker.reset_pending or app.controller is not controller:
        return
    app.mit.stop_stream()

    def ready(state):
        if app.controller is controller:
            worker.reset_pending = False
            log.info("action", what="Reset Drive", ok=True)
            if state == "ERROR-PASSIVE":
                app.note(
                    T("驅動器已回應，但介面仍為 ERROR-PASSIVE。請中斷後再連線，選擇修復介面。"), theme.WARN
                )
                return
            if state not in (None, "ERROR-ACTIVE"):
                app.note(T("請檢查 CAN 介面"), theme.WARN)
                return
            app.note(T("驅動器已重新開機，通訊已恢復。"), theme.OK)

    def failed(exc):
        if app.controller is not controller:
            return
        if isinstance(exc, JobCancelled):
            worker.reset_pending = False
            return
        log.info("action", what="Reset Drive", error=repr(exc))
        hint = T("無法確認驅動器已重新開機，已暫停輪詢。請確認驅動器就緒後重新連線。")
        app.note(hint, theme.DANGER)
        messagebox.showerror("Reset Drive", f"{hint}\n\n{exc}")

    app.note(T("等待驅動器重新開機…"))
    worker.submit(lambda: _reset(app, controller, motor), ready, failed)
    worker.reset_pending = True


def cancel_message(exc, what):
    if str(exc) == "Reset Drive":
        return T("{what}：重置後尚未確認通訊，未執行。", what=what)
    return T("{what}：已按停止，未執行", what=what)
