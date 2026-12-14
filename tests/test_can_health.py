# ruff: noqa: F811  (Tk fixture imported from test_hmi)
"""The controller state is independent of SDO link status. No real CAN interface is opened."""

import threading

import pytest
from test_hmi import _connect, _pump, _until, app  # noqa: F401

from dexmart_hmi import detect, theme
from dexmart_hmi.worker import FINE


def _interface(app, monkeypatch, read):
    _connect(app)
    monkeypatch.setattr(detect, "can_state", read)
    app.settings.update(backend="socketcan", channel="testcan")
    app.connected_with = dict(app.settings)
    app._watch()


@pytest.mark.parametrize("state", ["ERROR-PASSIVE", "ERROR-WARNING", "BUS-OFF"])
def test_controller_warning_survives_good_reads_then_clears(app, monkeypatch, state):
    reported = [state]
    _interface(app, monkeypatch, lambda channel: reported[0])
    _until(app, lambda: state in app.can_label.cget("text"))
    app._set_status(FINE, None)
    assert "testcan" in app.can_label.cget("text")
    assert "連線正常" not in app.status_label.cget("text")
    assert app.status_dot.cget("fg") != theme.OK
    app.note("urgent", theme.DANGER)
    app._set_status(FINE, None)
    assert app.status_label.cget("text") == "urgent" and state in app.can_label.cget("text")
    reported[0] = "ERROR-ACTIVE"
    app._watch()
    _until(app, lambda: not app.can_label.cget("text"))
    assert app.status_label.cget("text") == "urgent"
    app._note_until = 0
    app._set_status(FINE, None)
    assert app.status_label.cget("text") == "連線正常"


def test_a_failed_query_cannot_clear_passive(app, monkeypatch):
    reported = ["ERROR-PASSIVE"]
    _interface(app, monkeypatch, lambda channel: reported[0])
    _until(app, lambda: "ERROR-PASSIVE" in app.can_label.cget("text"))
    reported[0] = ""
    app._watch()
    _until(app, lambda: "未更新" in app.can_label.cget("text"))
    assert "ERROR-PASSIVE" in app.can_label.cget("text")
    app.disconnect()
    assert not app.can_label.cget("text")


def test_slow_old_probe_cannot_block_the_worker_or_leak_across_reconnect(app, monkeypatch):
    started, release, worker = threading.Event(), threading.Event(), threading.Event()
    callers = []

    def slow(channel):
        callers.append(threading.current_thread())
        started.set()
        release.wait(4)
        return "ERROR-PASSIVE"

    try:
        _interface(app, monkeypatch, slow)
        assert started.wait(1)
        app._watch()
        app.worker.submit(worker.set)
        assert worker.wait(1)
        assert len(callers) == 1 and callers[0] not in (threading.current_thread(), app.worker._thread)
        app.disconnect()
        app.settings.update(backend="mock", channel="mock")
        _connect(app)
    finally:
        release.set()
    _pump(app, 0.25)
    assert not app.can_label.cget("text")


def test_mock_never_checks_a_named_real_interface(app, monkeypatch):
    called = []
    monkeypatch.setattr(detect, "can_state", lambda channel: called.append(channel))
    _connect(app)
    app._watch()
    _pump(app, 0.15)
    assert called == []


def test_live_interface_warning_follows_language_without_another_link_error(app, monkeypatch):
    _interface(app, monkeypatch, lambda channel: "ERROR-PASSIVE")
    _until(app, lambda: "ERROR-PASSIVE" in app.can_label.cget("text"))
    app.deiconify()
    app.set_language("en")
    app._note_until = 0
    _pump(app, 0.3)
    app._set_status(FINE, None)
    assert "ERROR-PASSIVE" in app.can_label.cget("text")
    assert app.can_label.winfo_ismapped() and app.can_label.winfo_width() >= app.can_label.winfo_reqwidth()
    assert "Check the CAN interface" in app.status_label.cget("text")
    app.set_language("zh_TW")
    _pump(app, 0.2)


def test_unavailable_initial_state_is_not_active(app, monkeypatch):
    _interface(app, monkeypatch, lambda channel: "")
    _until(app, lambda: "介面狀態不明" in app.can_label.cget("text"))
    app._note_until = 0
    app._set_status(FINE, None)
    assert "連線正常" not in app.status_label.cget("text")
    assert app._can_state() == ""
