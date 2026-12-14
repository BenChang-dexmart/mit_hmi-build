# ruff: noqa: F811  (imported Tk fixtures)
"""An error delivered only through a later Tk timer is lost at exit."""

import threading
from types import MethodType

import pytest
from test_hmi import _connect, _until, app, multi  # noqa: F401


def _record(window, monkeypatch):
    events = []

    def alert(title, text, **kwargs):
        assert threading.current_thread() is threading.main_thread()
        events.append(text)

    monkeypatch.setattr("tkinter.messagebox.showerror", alert)
    destroy = window.destroy

    def finish():
        events.append("destroy")
        destroy()
        window._quit = lambda: None  # the fixture would otherwise quit the destroyed root again

    monkeypatch.setattr(window, "destroy", finish)
    return events


def _fail(motor, reason):
    def stop(self):
        raise TimeoutError(reason)

    motor._register_stop(MethodType(stop, motor))


@pytest.mark.parametrize("before", ["none", "stop", "disconnect"])
def test_exit_reports_unconfirmed_stop_before_destroy(app, monkeypatch, before):
    _connect(app)
    events = _record(app, monkeypatch)
    _fail(app.motor, "lost acknowledgement")
    if before == "stop":
        app.emergency_stop()
    if before == "disconnect":
        app.disconnect()
    for thread in app.stop_threads:
        thread.join(3)
        assert not thread.is_alive()
    app._quit()
    if not events:
        _until(app, lambda: "destroy" in events)
    assert len(events) == 2 and events[-1] == "destroy"
    assert "Node 6" in events[0] and events[0].count("lost acknowledgement") == 1


def test_exit_reports_errors_from_close_itself(multi, monkeypatch):
    events = _record(multi, monkeypatch)
    controller = multi.controller

    def only_close_fails(motors):
        if threading.current_thread() is threading.main_thread():
            return {6: ["first"], 7: ["second"]}
        return {}

    monkeypatch.setattr(controller, "run_stops", only_close_fails)
    multi._quit()
    assert len(events) == 2 and events[-1] == "destroy"
    assert "Node 6: first" in events[0] and "Node 7: second" in events[0]
    assert controller.transport.closed


def test_exit_does_not_erase_an_earlier_failure_when_close_succeeds(app, monkeypatch):
    _connect(app)
    events = _record(app, monkeypatch)
    motor = app.motor

    def single_failure(self):
        self._stop_actions.remove(action)
        raise TimeoutError("first attempt")

    action = MethodType(single_failure, motor)
    motor._register_stop(action)
    app.emergency_stop()
    app.stop_threads[0].join(3)
    app._quit()
    assert len(events) == 2 and "first attempt" in events[0]


def test_exit_does_not_block_on_pending_stop_or_silently_claim_success(app, monkeypatch):
    _connect(app)
    events = _record(app, monkeypatch)
    entered, release = threading.Event(), threading.Event()

    def delayed(motor):
        entered.set()
        release.wait(5)

    app._start_net_io_stops([app.motor], delayed)
    assert entered.wait(2)
    pending = app.stop_threads[0]
    try:
        app._quit()
        assert pending.is_alive()
        assert len(events) == 2 and "Node 6" in events[0] and "未完成" in events[0]
    finally:
        release.set()
        pending.join(2)


def test_exit_does_not_repeat_a_delivered_alert(app, monkeypatch):
    _connect(app)
    events = _record(app, monkeypatch)

    def failure(motor):
        raise TimeoutError("already shown")

    app._start_net_io_stops([app.motor], failure)
    _until(app, lambda: events)
    app._quit()
    assert len(events) == 2 and events[-1] == "destroy" and "already shown" in events[0]


def test_clean_exit_has_no_alarm(app, monkeypatch):
    _connect(app)
    events = _record(app, monkeypatch)
    app._quit()
    assert events == ["destroy"]


def test_exit_keeps_a_uart_free_alert_queued_just_before_quit(app, monkeypatch):
    app.settings.update(backend="mock-uart", channel="mock", nodes="6")
    _connect(app)
    events = _record(app, monkeypatch)
    monkeypatch.setattr(app.minimaster, "_free_uart", lambda transport: ["SubID 6: no reply"])
    app.disconnect()
    app._quit()
    if not events:
        _until(app, lambda: "destroy" in events)
    assert any("FREE" in text and "SubID 6" in text for text in events[:-1])


def test_exit_displays_a_close_exception_even_after_a_successful_stop(app, monkeypatch):
    _connect(app)
    close = app.controller.close
    events = _record(app, monkeypatch)

    def broken_close():
        close()
        raise OSError("close failed")

    monkeypatch.setattr(app.controller, "close", broken_close)
    app._quit()
    assert "Node 6" in events[0] and "close failed" in events[0]


def test_real_mock_disconnect_close_error_is_visible_without_a_tk_timer(app, monkeypatch):
    _connect(app)
    events = _record(app, monkeypatch)
    controller = app.controller
    original = controller.run_stops

    def fail_in_worker(motors):
        if threading.current_thread() is app.worker._thread:
            return {6: ["close retry rejected"]}
        return original(motors)

    monkeypatch.setattr(controller, "run_stops", fail_in_worker)
    app.disconnect()
    # Ensure the close completed but leave both Tk result deliveries queued.
    closed = threading.Event()
    app.worker.submit(closed.set)
    assert closed.wait(3)
    app._quit()
    assert "close retry rejected" in events[0] and events[-1] == "destroy"


def test_exit_alert_can_neither_reenter_close_nor_restart_control(app, monkeypatch):
    _connect(app)
    _fail(app.motor, "timeout")
    controller = app.controller
    events = _record(app, monkeypatch)

    def alert(*args, **kwargs):
        events.append("warning")
        assert controller.transport.closed
        app._quit()

    monkeypatch.setattr("tkinter.messagebox.showerror", alert)
    app._quit()
    assert events == ["warning", "destroy"]


def test_immediate_quit_waits_for_disconnect_cleanup(app, monkeypatch):
    _connect(app)
    events = _record(app, monkeypatch)
    controller = app.controller
    release = threading.Event()
    entered = threading.Event()
    app.worker.submit(lambda: entered.set() or release.wait(5))
    assert entered.wait(2)
    close = controller.close

    def fail_after_close():
        close()
        raise OSError("delayed close failure")

    monkeypatch.setattr(controller, "close", fail_after_close)
    try:
        app.disconnect()
        app._quit()
        app._quit()  # pending cleanup must not start a second shutdown
        assert app._quitting and not events
    finally:
        release.set()
    _until(app, lambda: events)
    assert controller.transport.closed and events[-1] == "destroy" and not app._quitting
    assert "delayed close failure" in events[0]


def test_exit_stops_before_saving_and_closes_after_emergency_pass(app, monkeypatch):
    _connect(app)
    events = _record(app, monkeypatch)
    controller = app.controller
    disable = controller.disable_all

    def first(**kwargs):
        events.append("fd")
        return disable(**kwargs)

    monkeypatch.setattr(controller, "disable_all", first)
    monkeypatch.setattr(controller, "run_stops", lambda motors: events.append("stops") or {})
    monkeypatch.setattr(app, "save", lambda: events.append("save"))
    app._quit()
    assert events == ["fd", "stops", "stops", "save", "destroy"]


def test_stop_status_query_only_reads_and_keeps_write_interlock(app, monkeypatch):
    _connect(app)
    controller = app.controller
    motor = app.motor
    drive = controller.transport.drives[motor.node]
    drive.od[(0x3014, 0)] = 3
    drive.od[(0x6041, 0)] = 0x227
    drive.od[(0x606C, 0)] = 0xFFFFFFFE
    motor._write_blocked = True
    controller.session.channel(motor.node).uncertain_downloads.add(bytes.fromhex("143000"))
    messages = []
    monkeypatch.setattr(app, "warn", lambda title, msg: messages.append(msg))
    start = len(controller.transport.sent)
    app._stops.inspect()
    _until(app, lambda: messages)
    assert all(
        s in messages[0] for s in ("3014h Net IO X  0x0003", "6041h 狀態字  0x0227", "606Ch 實際速度  -2")
    )
    assert "不能證明" not in messages[0]
    assert "3014h:00h" in messages[0]
    assert controller.session.unconfirmed_downloads(motor.node) == ((0x3014, 0),)
    assert motor._write_blocked
    requests = [f.data for f in controller.transport.sent[start:] if f.can_id == 0x606]
    assert all(data[0] == 0x40 for data in requests)


def test_status_observation_rejected_after_a_stop(app, monkeypatch):
    _connect(app)
    jobs = []
    messages = []
    monkeypatch.setattr(app, "warn", lambda title, msg: messages.append(msg))
    monkeypatch.setattr(app, "run", lambda fn, done, title: jobs.append((fn, done)))
    app._stops.inspect()
    sample, show = jobs.pop()
    rows = sample()
    app.count_stop()
    assert sample() is None
    show(rows)
    assert not messages


@pytest.mark.parametrize("disconnect", [True, False])
def test_quit_deadline_reports_unfinished_stop(app, monkeypatch, disconnect):
    _connect(app)
    events = _record(app, monkeypatch)
    controller = app.controller
    release = threading.Event()
    entered = threading.Event()
    monkeypatch.setattr("dexmart_hmi.stop_reports._QUIT_TIMEOUT", 0.1)

    def stuck(*args):
        entered.set()
        release.wait(3)
        return {}

    try:
        if disconnect:
            monkeypatch.setattr(controller, "close", stuck)
            app.disconnect()
            assert entered.wait(1)
        else:
            monkeypatch.setattr(controller, "run_stops", stuck)
        app._quit()
        if not events:
            _until(app, lambda: events, timeout=1)
        assert entered.is_set() and events[-1] == "destroy"
        assert "Node 6" in events[0] and "未完成" in events[0]
    finally:
        release.set()
