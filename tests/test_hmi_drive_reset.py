# ruff: noqa: F811
from test_hmi import _connect, _drive, _pump, _until, app  # noqa: F401

from dexmart.frame import Frame


def test_reset_silent_until_new_matching_boot(app, monkeypatch):
    _connect(app)
    bus = app.controller.transport
    monkeypatch.setattr(app, "confirm", lambda *args: True)
    monkeypatch.setattr(_drive(app), "_nmt", lambda command: [])
    bus.inject_rx(Frame(0x706, b"\x00"))
    _until(app, lambda: app.motor.heartbeat is not None)
    app.reset_node()
    _until(app, lambda: any(f.can_id == 0 and f.data == b"\x81\x06" for f in bus.sent))
    count = len(bus.sent)
    bus.inject_rx(Frame(0x707, b"\x00"))
    bus.inject_rx(Frame(0x706, b"\x7f"))
    ran = []
    app.worker.submit(lambda: ran.append(True))
    _pump(app, 0.7)
    assert not ran and len(bus.sent) == count
    bus.inject_rx(Frame(0x706, b"\x00"))
    bus.inject_rx(Frame(0x706, b"\x7f"))
    _until(app, lambda: len(bus.sent) > count)
    assert bus.sent[count].data[:4] == b"\x40\x01\x10\x00"
    _until(app, lambda: not app.worker.reset_pending)
    assert not ran


def test_no_boot_stays_paused_until_disconnect(app, monkeypatch):
    _connect(app)
    bus = app.controller.transport
    errors = []
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda *args, **kw: errors.append(args))
    monkeypatch.setattr(app, "confirm", lambda *args: True)
    monkeypatch.setattr("dexmart_hmi.drive_reset.BOOT_TIMEOUT", 0.15)
    monkeypatch.setattr(_drive(app), "_nmt", lambda command: [])
    app.reset_node()
    _until(app, lambda: errors)
    assert "no CANopen boot-up" in errors[0][1]
    count = len(bus.sent)
    _pump(app, 0.7)
    assert len(bus.sent) == count and app.worker.reset_pending
    app.disconnect()
    assert not app.worker.reset_pending


def test_immediate_boot_and_readback(app, monkeypatch):
    _connect(app)
    bus = app.controller.transport
    monkeypatch.setattr(app, "confirm", lambda *args: True)
    app.reset_node()
    _until(app, lambda: not app.worker.reset_pending)
    index = next(i for i, f in enumerate(bus.sent) if f.can_id == 0 and f.data == b"\x81\x06")
    assert bus.sent[index + 1].data[:4] == b"\x40\x01\x10\x00"


def test_disconnect_during_boot_wait(app, monkeypatch):
    _connect(app)
    bus = app.controller.transport
    monkeypatch.setattr(app, "confirm", lambda *args: True)
    monkeypatch.setattr(_drive(app), "_nmt", lambda command: [])
    app.reset_node()
    _until(app, lambda: any(f.can_id == 0 and f.data == b"\x81\x06" for f in bus.sent))
    app.disconnect()
    _until(app, app.worker.idle, 2.0)
    assert not app.worker.reset_pending
