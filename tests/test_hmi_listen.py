# ruff: noqa: F811  (the `app` fixture is imported from test_hmi and named again as each test's argument)

import os
import threading
import time
import zipfile
from types import SimpleNamespace

import pytest
from test_hmi import _connect, _pump, _recorder, _until, app  # noqa: F401  (app is a fixture)

from dexmart import modbus
from dexmart.busrecord import EFF_FLAG, ERR_FLAG, RTR_FLAG
from dexmart.listen import Ended, ListenRefused, ListenSpec, Refusal
from dexmart.transport import listen_mock, listen_uart


@pytest.fixture
def bus(monkeypatch):
    bus = listen_mock.MockBus()
    monkeypatch.setattr(listen_mock, "BUS", bus)
    return bus


@pytest.fixture
def tx_witness(monkeypatch):
    from dexmart import controller, session
    from dexmart.transport import mock, modbus_serial, pycan, socketcan
    from dexmart_hmi import app as hmi_app

    seen = []

    def watch(owner, name):
        original = getattr(owner, name)

        def recorded(*args, **kwargs):
            seen.append(f"{owner.__name__}.{name}")
            return original(*args, **kwargs)

        monkeypatch.setattr(owner, name, recorded)

    watch(hmi_app, "_open_controller")
    watch(controller.Controller, "__init__")
    watch(session.Session, "__init__")
    watch(session.Session, "_send")
    watch(mock.MockTransport, "send")
    watch(mock.MockSerialPort, "write")
    watch(socketcan.SocketCanTransport, "send")
    watch(pycan.PyCanTransport, "send")
    for name in ("send_raw", "read_node", "pulse_dtr"):
        watch(modbus_serial.ModbusSerialTransport, name)
    return seen


def _listen(app):
    from dexmart_hmi.listen_mode import On

    win = app.minimaster
    win.show()
    win.listen_only_box.invoke()
    _until(app, lambda: isinstance(app.listen.state, On))
    return win


def _stop_listening(app):
    from dexmart_hmi.listen_mode import Off

    app.minimaster.listen_only_box.invoke()
    _until(app, lambda: isinstance(app.listen.state, Off))


def _held_worker(app):
    started, release = threading.Event(), threading.Event()
    app.worker.submit(lambda: (started.set(), release.wait(10)), keep=True)
    _until(app, started.is_set)
    return release


def _captures():
    from dexmart_hmi.listen_mode import capture_dir

    return sorted(capture_dir().glob("*"))


def _hmi_log():
    from dexmart_hmi import log

    return log.path.read_text(encoding="utf-8")


def test_the_tx_witness_sees_a_normal_connect(app, tx_witness):
    _connect(app)
    assert "dexmart_hmi.app._open_controller" in tx_witness
    assert "Session._send" in tx_witness and "MockTransport.send" in tx_witness


def test_listening_sends_nothing_whatever_is_pressed(app, tx_witness, bus, tmp_path, monkeypatch):
    rec = _recorder(app, monkeypatch)
    monkeypatch.setattr("tkinter.messagebox.showinfo", lambda *a, **k: None)
    win = _listen(app)
    bus.inject(0x706, b"\x05")
    win.entry.set("606#4001100000000000")
    win.send_frame()
    commands = tmp_path / "stops.CL"
    commands.write_text("CMD 606#4001100000000000\nDELAY 10\nCMD 006#FFFFFFFFFFFFFFFD\n", encoding="utf-8")
    win.load_list(commands)
    win.start_list()
    app.emergency_stop()
    app.event_generate("<Escape>")
    for open_tool in (
        app.open_mit,
        app.open_mit_group,
        app.open_cia402,
        app.open_netio,
        app.md_window.show,
        app.md_lite_window.show,
        app.open_copy,
        app.show_info,
        app.reset_node,
        app.pages["monitor"].clear_history,
    ):
        open_tool()
    for tab in app.notebook.tabs():
        app.notebook.select(tab)
        _pump(app, 0.1)
    app.btn_connect.invoke()
    app.connect()
    app.disconnect()
    _pump(app, 3.0)
    app.export_diagnostics(tmp_path / "diag.zip")
    app.set_language("en")
    _pump(app, 2.0)
    app.set_language("zh_TW")
    _pump(app, 2.0)
    assert app.controller is None and not app._connecting
    _stop_listening(app)
    assert tx_witness == [] and rec.warnings
    assert (bus.opened, bus.closed) == (1, 1)


def test_frames_from_other_nodes_show_in_the_window_and_go_to_the_file_the_status_names(app, bus, tmp_path):
    win = _listen(app)
    capture = app.listen.state.capture
    bus.inject(0x706, b"\x05", t=1765360215.5)
    bus.inject(0x086, bytes.fromhex("1032810000000000"), t=1765360215.6)
    bus.inject(EFF_FLAG | 0x18FF50E5, bytes.fromhex("0102"), t=1765360215.7)
    bus.inject(RTR_FLAG | 0x606, dlc=8, t=1765360215.8)
    bus.inject(ERR_FLAG | 0x040, bytes(8), t=1765360215.9)
    _until(app, lambda: "bus-off" in win.text.get("1.0", "end"))
    shown = win.text.get("1.0", "end")
    for line in (
        "RX  706#05",
        "RX  086#10 32 81 00 00 00 00 00",
        "RX  18FF50E5#01 02",
        "RX  606#R8",
        "ERR  bus-off",
    ):
        assert line in shown
    status = win.status.cget("text")
    assert "純監聽" in status and "5" in status and str(capture.file) in status
    assert "純監聽" in app.conn_text.cget("text") and "can0" in app.conn_text.cget("text")
    assert app.status_label.cget("text") == "純監聽中"
    assert app.access_level == 0

    path = app.export_diagnostics(tmp_path / "diag.zip")
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        info = z.read("info.txt").decode("utf-8")
        assert [name for name in names if name.startswith("listen/")] == [f"listen/{capture.file.name}"]
        assert "706#05" in z.read(f"listen/{capture.file.name}").decode("ascii")
    assert str(capture.file) in info
    assert _captures() == [capture.file]

    _stop_listening(app)
    assert capture.file.read_text(encoding="ascii").splitlines() == [
        "(1765360215.500000) can0 706#05",
        "(1765360215.600000) can0 086#1032810000000000",
        "(1765360215.700000) can0 18FF50E5#0102",
        "(1765360215.800000) can0 606#R8",
        "(1765360215.900000) can0 20000040#0000000000000000",
    ]
    assert capture.file.parent == tmp_path / "dexmart_hmi" / "captures"
    assert _captures() == [capture.file]
    assert app.conn_text.cget("text") == "" and app.status_label.cget("text") == "連接埠未開啟"
    assert "已取消勾選" in win.status.cget("text") and str(capture.file) in win.status.cget("text")
    with zipfile.ZipFile(app.export_diagnostics(tmp_path / "after.zip")) as z:
        assert [name for name in z.namelist() if name.startswith("listen/")] == [
            f"listen/{capture.file.name}"
        ]
        logged = "".join(z.read(name).decode("utf-8") for name in z.namelist() if name.startswith("logs/"))
    file, size = str(capture.file), capture.file.stat().st_size
    assert "dexmart.listen: listen-only on can0: mock bus" in logged
    assert f"listen ended reason='closed by user' file={file!r} frames=5 bytes={size} " in logged


def test_a_capture_over_the_zip_limit_is_named_in_the_zip_and_left_out(app, bus, tmp_path, monkeypatch):
    from dexmart_hmi import listen_mode

    _listen(app)
    capture = app.listen.state.capture
    for _ in range(400):
        bus.inject(0x706, b"\x05")
    _until(app, lambda: capture.total == 400)
    _stop_listening(app)
    size = capture.file.stat().st_size
    monkeypatch.setattr(listen_mode, "ZIP_MAX_BYTES", size - 1)
    with zipfile.ZipFile(app.export_diagnostics(tmp_path / "diag.zip")) as z:
        assert [name for name in z.namelist() if name.startswith("listen/")] == []
        assert f"listen {capture.file} {size} bytes (not in this zip)" in z.read("info.txt").decode("utf-8")


def test_the_send_widgets_are_off_while_listening_and_back_afterwards(app, bus, tmp_path):
    win = app.minimaster
    commands = tmp_path / "read.CL"
    commands.write_text("CMD 606#4001100000000000\n", encoding="utf-8")
    win.load_list(commands)
    assert win.start_button.instate(["!disabled"])
    _listen(app)
    assert all(widget.instate(["disabled"]) for widget in win.send_widgets)
    assert win.start_button.instate(["disabled"]) and win.open_button.instate(["disabled"])
    win._close()
    assert win.start_button.instate(["disabled"])
    win.show()
    _stop_listening(app)
    assert all(widget.instate(["!disabled"]) for widget in win.send_widgets)
    assert win.start_button.instate(["!disabled"]) and win.open_button.instate(["!disabled"])


def test_connect_and_the_settings_dialog_are_refused_while_listening_and_work_again_after(
    app, bus, monkeypatch
):
    from dexmart_hmi import app as hmi_app

    rec = _recorder(app, monkeypatch)
    _listen(app)
    assert app.adapter_taken and str(app.btn_connect.cget("state")) == "disabled"
    app.connect()
    assert app.controller is None and not app._connecting
    monkeypatch.setattr(hmi_app, "ConnectDialog", lambda *a, **k: pytest.fail("the dialog opened"))
    app.edit_settings()
    assert len(rec.warnings) == 1 and "純監聽" in rec.warnings[0]
    _stop_listening(app)
    assert not app.adapter_taken and str(app.btn_connect.cget("state")) == "normal"
    _connect(app)
    assert app.motor is not None


def test_a_settings_dialog_built_while_listening_cannot_search(app, bus, tx_witness, monkeypatch):
    from dexmart_hmi import app as hmi_app
    from dexmart_hmi import search

    ran = []
    monkeypatch.setattr(search, "run", lambda *a, **k: ran.append(a))
    _listen(app)
    dialog = hmi_app.ConnectDialog(app, app.settings)
    assert dialog.search_button.instate(["disabled"])
    dialog.search_button.state(["!disabled"])
    dialog._search_clicked()
    _pump(app, 0.5)
    assert not dialog._searching and dialog.search_button.instate(["disabled"])
    assert ran == [] and tx_witness == [] and bus.opened == 1
    dialog.destroy()
    _stop_listening(app)
    dialog = hmi_app.ConnectDialog(app, app.settings)
    assert dialog.search_button.instate(["!disabled"])
    dialog.destroy()


def test_the_box_is_refused_while_connected_or_connecting_or_with_the_settings_dialog_open(
    app, bus, monkeypatch
):
    from dexmart_hmi import app as hmi_app
    from dexmart_hmi.listen_mode import Off

    rec = _recorder(app, monkeypatch)
    win = app.minimaster
    win.show()
    release = _held_worker(app)
    app.connect()
    assert app._connecting
    app.listen.set(True)
    assert isinstance(app.listen.state, Off) and len(rec.warnings) == 1 and not win.listen_only.get()
    release.set()
    _until(app, lambda: app.motor is not None)
    assert win.listen_only_box.instate(["disabled"])
    app.listen.set(True)
    assert isinstance(app.listen.state, Off) and len(rec.warnings) == 2
    app.disconnect()
    _until(app, lambda: not app.worker.busy())
    assert win.listen_only_box.instate(["!disabled"])

    dialog = hmi_app.ConnectDialog(app, app.settings)
    app.listen.set(True)
    assert isinstance(app.listen.state, Off) and len(rec.warnings) == 3
    dialog.destroy()
    assert bus.opened == 0


@pytest.fixture
def line(monkeypatch):
    line = listen_mock.MockLine()
    monkeypatch.setattr(listen_mock, "LINE", line)
    monkeypatch.setattr(listen_uart, "time", SimpleNamespace(time=lambda: 1765360215.5))
    return line


READ = modbus.read_request(0x11, 0x8000, 5)
WRITE = modbus.write_request(0xFF, 0x0912, 6)
READ_LINE = "(1765360215.500000) /dev/ttyUSB0 RTU 11 03 80 00 00 05 " + READ[-2:].hex(" ").upper()


def test_the_tx_witness_sees_a_normal_uart_connect(app, tx_witness):
    app.settings.update(backend="mock-uart", channel="mock", nodes="6")
    _connect(app)
    assert "MockSerialPort.write" in tx_witness


def test_listening_on_a_uart_link_records_the_line_and_sends_nothing_whatever_is_pressed(
    app, tx_witness, line, monkeypatch
):
    rec = _recorder(app, monkeypatch)
    app.settings.update(backend="mock-uart", channel="/dev/ttyUSB0", baud=57600, parity="E")
    win = _listen(app)
    capture = app.listen.state.capture
    assert capture.spec == ListenSpec("mock-uart", "/dev/ttyUSB0", 57600, (8, "E", 1))
    line.inject(READ + b"\x00" + WRITE)
    _until(app, lambda: "FF 06" in win.text.get("1.0", "end"))
    shown = win.text.get("1.0", "end")
    for text in ("RTU  11 03 80 00 00 05", "RAW  00\n", "RTU  FF 06 09 12 00 06"):
        assert text in shown
    status = win.status.cget("text")
    assert "純監聽 /dev/ttyUSB0" in status and "57600" in status and str(capture.file) in status
    assert app.status_label.cget("text") == "純監聽中"

    win.entry.set("11 03 80 00 00 05")
    win.send_frame()
    app.emergency_stop()
    app.event_generate("<Escape>")
    for press in (app.btn_connect.invoke, app.connect, app.reset_node, app.md_window.show, app.disconnect):
        press()
    _pump(app, 1.0)
    assert app.controller is None and not app._connecting
    _stop_listening(app)
    assert tx_witness == [] and rec.warnings
    assert (line.opened, line.closed) == (1, 1)
    assert capture.file.read_text(encoding="ascii").splitlines() == [
        READ_LINE,
        "(1765360215.500000) /dev/ttyUSB0 RAW 00",
        "(1765360215.500000) /dev/ttyUSB0 RTU FF 06 09 12 00 06 " + WRITE[-2:].hex(" ").upper(),
    ]
    assert "已取消勾選" in win.status.cget("text") and str(capture.file) in win.status.cget("text")
    logged = _hmi_log()
    assert "listen-only on /dev/ttyUSB0: mock line" in logged
    assert f"listen ended reason='closed by user' file={str(capture.file)!r} frames=3 " in logged


def test_a_modbus_ascii_line_is_refused(app, line, monkeypatch):
    from dexmart_hmi.listen_mode import Off

    rec = _recorder(app, monkeypatch)
    app.settings.update(backend="mock-uart", channel="/dev/ttyUSB0", protocol="ascii")
    app.minimaster.show()
    app.listen.set(True)
    assert isinstance(app.listen.state, Off) and line.opened == 0 and not app.minimaster.listen_only.get()
    assert len(rec.warnings) == 1 and "ASCII" in rec.warnings[0]


def test_a_serial_port_that_does_not_open_is_one_error_box_and_leaves_no_recording(app, monkeypatch):
    from dexmart_hmi.listen_mode import Off, Opening

    def no_such_port(port, baud, line):
        raise OSError(f"cannot open serial port {port}: [Errno 2] No such file or directory")

    monkeypatch.setattr(listen_uart, "open_listener", no_such_port)
    rec = _recorder(app, monkeypatch)
    app.settings.update(backend="uart", channel="/dev/ttyUSB9")
    app.minimaster.show()
    app.listen.set(True)
    assert isinstance(app.listen.state, Opening)
    _until(app, lambda: isinstance(app.listen.state, Off) and rec.errors)
    assert len(rec.errors) == 1 and "/dev/ttyUSB9" in rec.errors[0]
    assert _captures() == [] and not app.minimaster.listen_only.get()


def test_a_pulled_serial_adapter_ends_the_mode_and_keeps_what_was_recorded(app, line, monkeypatch):
    from dexmart_hmi.listen_mode import Off

    rec = _recorder(app, monkeypatch)
    app.settings.update(backend="mock-uart", channel="/dev/ttyUSB0")
    win = _listen(app)
    capture = app.listen.state.capture
    line.inject(READ + WRITE[:6])
    _until(app, lambda: capture.total == 1)
    line.unplug()
    _until(app, lambda: isinstance(app.listen.state, Off))
    assert "轉接器讀取失敗" in win.status.cget("text") and line.closed == 1
    assert capture.file.read_text(encoding="ascii").splitlines() == [
        READ_LINE,
        "(1765360215.500000) /dev/ttyUSB0 RAW FF 06 09 12 00 06",
    ]
    assert "listen ended reason='read error'" in _hmi_log() and not rec.errors and not rec.warnings


def _disconnect_with_a_recorded_close(app, monkeypatch, wait=None):
    events = []
    close = app.controller.close

    def recorded_close():
        events.append("close begins")
        if wait is not None:
            wait.wait(10)
        close()
        events.append("close ended")

    monkeypatch.setattr(app.controller, "close", recorded_close)
    open_listener = listen_mock.open_listener
    monkeypatch.setattr(
        listen_mock, "open_listener", lambda bitrate: events.append("listen opens") or open_listener(bitrate)
    )
    app.disconnect()
    return events


def test_a_tick_while_the_disconnect_still_closes_the_adapter_is_refused(app, bus, monkeypatch):
    from dexmart_hmi.listen_mode import Off, On

    rec = _recorder(app, monkeypatch)
    _connect(app)
    win = app.minimaster
    win.show()
    closed = threading.Event()
    events = _disconnect_with_a_recorded_close(app, monkeypatch, wait=closed)
    _until(app, lambda: events == ["close begins"])
    win.listen_only_box.invoke()
    assert isinstance(app.listen.state, Off) and not win.listen_only.get() and not app.adapter_taken
    assert len(rec.warnings) == 1 and "中斷連線" in rec.warnings[0]
    assert app.status_label.cget("text") == "連接埠未開啟" and win.listen_only_box.instate(["!disabled"])
    closed.set()
    _until(app, app.worker.idle)
    win.listen_only_box.invoke()
    _until(app, lambda: isinstance(app.listen.state, On))
    assert events == ["close begins", "close ended", "listen opens"] and len(rec.warnings) == 1


def test_esc_cannot_put_a_disconnects_close_behind_the_listen_only_open(app, bus, monkeypatch):
    from dexmart_hmi.listen_mode import Off

    rec = _recorder(app, monkeypatch)
    _connect(app)
    win = app.minimaster
    win.show()
    release = _held_worker(app)
    events = _disconnect_with_a_recorded_close(app, monkeypatch)
    win.listen_only_box.invoke()
    jobs = app.worker._jobs
    take = jobs.get_nowait

    def take_while_the_worker_runs_on():
        job = take()
        release.set()
        end = time.monotonic() + 1.0
        while not jobs.empty() and time.monotonic() < end:
            time.sleep(0.005)
        return job

    # Worker.clear() takes the kept close out of the queue and puts it back; the worker thread runs on meanwhile
    monkeypatch.setattr(jobs, "get_nowait", take_while_the_worker_runs_on)
    app.emergency_stop()
    monkeypatch.setattr(jobs, "get_nowait", take)
    _until(app, lambda: "close ended" in events)
    _until(app, app.worker.idle)
    assert events == ["close begins", "close ended"] and bus.opened == 0
    assert isinstance(app.listen.state, Off) and len(rec.warnings) == 1


def _slow_open(monkeypatch):
    release = threading.Event()
    open_listener = listen_mock.open_listener

    def slow(bitrate):
        release.wait(10)
        return open_listener(bitrate)

    monkeypatch.setattr(listen_mock, "open_listener", slow)
    return release


def test_the_status_says_listening_only_once_the_adapter_is_open_and_esc_does_not_end_the_open(
    app, bus, monkeypatch
):
    from dexmart_hmi.listen_mode import On, Opening

    win = app.minimaster
    win.show()
    release = _slow_open(monkeypatch)
    win.listen_only_box.invoke()
    assert isinstance(app.listen.state, Opening) and app.adapter_taken
    assert win.listen_only_box.instate(["disabled"])
    assert app.status_label.cget("text") == "純監聽開啟中"
    _until(app, lambda: not app.worker.busy())
    app.emergency_stop()
    _pump(app, 0.2)
    assert isinstance(app.listen.state, Opening) and bus.opened == 0
    assert app.status_label.cget("text") == "純監聽開啟中"
    release.set()
    _until(app, lambda: isinstance(app.listen.state, On))
    assert app.status_label.cget("text") == "純監聽中" and bus.opened == 1
    release = _held_worker(app)
    win.listen_only_box.invoke()
    assert app.status_label.cget("text") == "純監聽關閉中"
    release.set()
    _until(app, lambda: not app.adapter_taken)
    assert app.status_label.cget("text") == "連接埠未開啟"


def test_esc_before_the_open_job_ran_leaves_the_adapter_untouched(app, bus, monkeypatch):
    from dexmart_hmi.listen_mode import Off, Opening

    win = app.minimaster
    win.show()
    release = _held_worker(app)
    monkeypatch.setattr(app.worker, "idle", lambda: True)  # Esc before the worker thread took the open job
    win.listen_only_box.invoke()
    assert isinstance(app.listen.state, Opening) and app.adapter_taken
    assert win.listen_only_box.instate(["disabled"])
    app.emergency_stop()
    release.set()
    _until(app, lambda: isinstance(app.listen.state, Off))
    _pump(app, 0.3)
    assert bus.opened == 0 and not win.listen_only.get() and not app.adapter_taken
    assert win.listen_only_box.instate(["!disabled"])
    assert _captures() == []


def test_esc_while_listening_keeps_recording(app, bus):
    from dexmart_hmi.listen_mode import On

    win = _listen(app)
    capture = app.listen.state.capture
    app.emergency_stop()
    win.event_generate("<Escape>")
    _pump(app, 0.3)
    bus.inject(0x706, b"\x05")
    _until(app, lambda: capture.total == 1)
    assert isinstance(app.listen.state, On) and win.listen_only.get() and bus.closed == 0


def test_connect_right_after_the_untick_waits_for_the_close(app, bus):
    from dexmart_hmi.listen_mode import Closing

    win = _listen(app)
    release = _held_worker(app)
    win.listen_only_box.invoke()
    assert isinstance(app.listen.state, Closing) and app.adapter_taken
    assert win.listen_only_box.instate(["disabled"])
    app.emergency_stop()
    app.connect()
    assert not app._connecting and bus.closed == 0
    release.set()
    _until(app, lambda: not app.adapter_taken)
    assert bus.closed == 1
    _connect(app)
    assert app.motor is not None


def test_a_language_change_keeps_the_recording_and_the_new_window_shows_it(app, bus):
    from dexmart_hmi.listen_mode import On

    win = _listen(app)
    capture = app.listen.state.capture
    bus.inject(0x706, b"\x05")
    _until(app, lambda: "706#05" in win.text.get("1.0", "end"))
    app.set_language("en")
    _pump(app, 2.0)
    new = app.minimaster
    assert new is not win and isinstance(app.listen.state, On) and app.listen.state.capture is capture
    assert new.listen_only.get() and all(widget.instate(["disabled"]) for widget in new.send_widgets)
    assert "Listen only" in app.conn_text.cget("text") and app.status_label.cget("text") == "Listening only"
    new.show()
    bus.inject(0x707, b"\x7f")
    _until(app, lambda: "707#7F" in new.text.get("1.0", "end"))
    app.set_language("zh_TW")
    _pump(app, 2.0)
    _stop_listening(app)
    assert [line.split()[-1] for line in capture.file.read_text(encoding="ascii").splitlines()] == [
        "706#05",
        "707#7F",
    ]


def test_closing_the_window_keeps_the_recording(app, bus):
    from dexmart_hmi.listen_mode import On

    win = _listen(app)
    capture = app.listen.state.capture
    win._close()
    bus.inject(0x706, b"\x05")
    _until(app, lambda: capture.total == 1)
    assert isinstance(app.listen.state, On) and win.state() == "withdrawn"
    win.show()
    bus.inject(0x707, b"\x7f")
    _until(app, lambda: "707#7F" in win.text.get("1.0", "end"))
    assert win.listen_only.get()


@pytest.mark.parametrize("state", ["off", "opening", "on", "closing"])
def test_quit_closes_the_capture_in_every_state(app, bus, state, monkeypatch):
    from dexmart_hmi import listen_mode
    from dexmart_hmi.listen_mode import Off, Opening

    win = app.minimaster
    win.show()
    release = threading.Event()
    release.set()
    if state == "opening":
        monkeypatch.setattr(listen_mode, "QUIT_WAIT_S", 0.2)
        release = _slow_open(monkeypatch)
        win.listen_only_box.invoke()
        assert isinstance(app.listen.state, Opening)
    elif state != "off":
        _listen(app)
        bus.inject(0x706, b"\x05")
        _until(app, lambda: app.listen.state.capture.total == 1)
    if state == "closing":
        release = _held_worker(app)
        win.listen_only_box.invoke()
    app.destroy = lambda: None
    try:
        app._quit()
    finally:
        del app.destroy
        release.set()
    assert isinstance(app.listen.state, Off)
    _until(app, lambda: not app.worker.busy())
    _pump(app, 0.3)
    assert bus.opened == bus.closed and not [t for t in threading.enumerate() if t.name == "dexmart-listen"]
    recordings = _captures()
    assert len(recordings) == (state in ("on", "closing"))
    for file in recordings:
        size = file.stat().st_size
        assert file.read_text(encoding="ascii").endswith("706#05\n")
        assert f"listen ended reason='quit' file={str(file)!r} frames=1 bytes={size} " in _hmi_log()


def test_an_adapter_that_cannot_listen_only_is_refused_with_one_box(app, bus, monkeypatch):
    from dexmart_hmi.listen_mode import Off

    rec = _recorder(app, monkeypatch)
    bus.offers_listen_only = False
    win = app.minimaster
    win.show()
    win.listen_only_box.invoke()
    _until(app, lambda: rec.errors)
    _pump(app, 0.3)
    assert isinstance(app.listen.state, Off) and not win.listen_only.get()
    assert len(rec.errors) == 1 and "listen-only" in rec.errors[0]
    assert str(app.btn_connect.cget("state")) == "normal" and bus.opened == 0
    assert _captures() == []


def test_an_open_that_timed_out_holds_the_adapter_until_it_is_released_and_leaves_no_recording(
    app, bus, monkeypatch
):
    from dexmart import listen
    from dexmart_hmi import listen_mode
    from dexmart_hmi.listen_mode import Off

    rec = _recorder(app, monkeypatch)
    monkeypatch.setattr(listen, "OPEN_TIMEOUT", 0.1)
    monkeypatch.setattr(listen_mode, "RELEASE_WAIT_S", 0.05)
    adapter_answers = _slow_open(monkeypatch)
    win = app.minimaster
    win.show()
    win.listen_only_box.invoke()
    _until(app, lambda: rec.errors)
    assert app.adapter_taken and app.status_label.cget("text") == "純監聽關閉中"
    assert app.conn_text.cget("text") == "" and win.status.cget("text") == ""
    app.connect()
    assert not app._connecting
    adapter_answers.set()
    _until(app, lambda: isinstance(app.listen.state, Off))
    assert len(rec.errors) == 1 and not app.adapter_taken and (bus.opened, bus.closed) == (1, 1)
    assert _captures() == [] and win.status.cget("text") == ""


def test_an_unplugged_adapter_ends_the_mode_and_frees_the_adapter(app, bus, monkeypatch):
    from dexmart_hmi.listen_mode import Off

    rec = _recorder(app, monkeypatch)
    win = _listen(app)
    capture = app.listen.state.capture
    bus.inject(0x706, b"\x05")
    _until(app, lambda: capture.total == 1)
    bus.unplug()
    _until(app, lambda: isinstance(app.listen.state, Off))
    _pump(app, 0.3)
    assert rec.errors == [] and rec.warnings == []
    for shown in (win.status.cget("text"), app.status_label.cget("text")):
        assert "轉接器讀取失敗" in shown and "mock adapter unplugged" in shown and str(capture.file) in shown
    assert not win.listen_only.get() and not app.adapter_taken and bus.closed == 1
    assert capture.file.read_text(encoding="ascii").endswith("706#05\n") and _captures() == [capture.file]
    size = capture.file.stat().st_size
    assert (
        f"listen ended reason='read error' file={str(capture.file)!r} frames=1 bytes={size} lost=0 "
        "error='OSError: mock adapter unplugged'"
    ) in _hmi_log()


def _save_as(app, monkeypatch, dest):
    monkeypatch.setattr("tkinter.filedialog.asksaveasfilename", lambda **k: str(dest))
    app.minimaster.save_dialog()
    _until(app, dest.exists)
    _until(app, app.worker.idle)
    return dest.read_text(encoding="ascii")


def test_save_while_listening_copies_the_file_as_written_so_far(app, bus, tmp_path, monkeypatch):
    win = _listen(app)
    capture = app.listen.state.capture
    bus.inject(0x706, b"\x05")
    _until(app, lambda: "706#05" in win.text.get("1.0", "end"))
    assert _save_as(app, monkeypatch, tmp_path / "copy.log").endswith("706#05\n") and capture.total == 1


def _listened_after_a_connection(app, bus):
    win = app.minimaster
    win.show()
    _connect(app)
    _until(app, lambda: len(win.log.capture) > 0)
    app.disconnect()
    _until(app, app.worker.idle)
    _listen(app)
    capture = app.listen.state.capture
    bus.inject(0x706, b"\x05", t=1765360215.5)
    _until(app, lambda: "706#05" in win.text.get("1.0", "end"))
    return capture


def test_save_copies_the_listened_capture_on_a_volume_with_coarse_file_times(app, bus, tmp_path, monkeypatch):
    capture = _listened_after_a_connection(app, bus)
    _stop_listening(app)
    written = capture.file.stat().st_mtime
    os.utime(capture.file, (written - 2, written - 2))  # FAT keeps modification times to 2 s
    assert _save_as(app, monkeypatch, tmp_path / "listened.log") == "(1765360215.500000) can0 706#05\n"


def test_save_after_clear_saves_what_the_window_shows_not_the_capture_it_showed(
    app, bus, tmp_path, monkeypatch
):
    win = app.minimaster
    capture = _listened_after_a_connection(app, bus)
    win.log.clear()
    assert win.text.get("1.0", "end").strip() == ""
    assert _save_as(app, monkeypatch, tmp_path / "cleared.log") == ""
    bus.inject(0x707, b"\x7f", t=1765360216.5)
    _until(app, lambda: "707#7F" in win.text.get("1.0", "end"))
    assert _save_as(app, monkeypatch, tmp_path / "listening.log").splitlines() == [
        "(1765360215.500000) can0 706#05",
        "(1765360216.500000) can0 707#7F",
    ]
    _stop_listening(app)
    win.log.clear()
    assert _save_as(app, monkeypatch, tmp_path / "stopped.log") == ""
    assert len(capture.file.read_text(encoding="ascii").splitlines()) == 2


def test_save_after_a_language_change_does_not_copy_a_capture_the_new_window_does_not_show(
    app, bus, tmp_path, monkeypatch
):
    _listened_after_a_connection(app, bus)
    _stop_listening(app)
    monitored = app.minimaster.log.candump_text()
    assert monitored and "706#05" not in monitored
    app.set_language("en")
    _pump(app, 2.0)
    try:
        app.minimaster.show()
        assert app.minimaster.text.get("1.0", "end").strip() == ""
        saved = _save_as(app, monkeypatch, tmp_path / "other-language.log")
        assert saved == monitored
    finally:
        app.set_language("zh_TW")
        _pump(app, 2.0)


def test_save_after_the_untick_saves_the_listened_frames_the_window_shows(app, bus, tmp_path, monkeypatch):
    win = app.minimaster
    win.show()
    _connect(app)
    _until(app, lambda: len(win.log.capture) > 0)
    app.disconnect()
    _until(app, app.worker.idle)
    before = _save_as(app, monkeypatch, tmp_path / "before.log")
    assert before == win.log.candump_text() and "706#05" not in before

    _listen(app)
    capture = app.listen.state.capture
    bus.inject(0x706, b"\x05", t=1765360215.5)
    _until(app, lambda: "706#05" in win.text.get("1.0", "end"))
    _stop_listening(app)
    assert _save_as(app, monkeypatch, tmp_path / "listened.log") == "(1765360215.500000) can0 706#05\n"
    assert capture.file.read_text(encoding="ascii") == "(1765360215.500000) can0 706#05\n"

    shown = win.text.get("1.0", "end")
    _connect(app)
    seen = len(win.log.capture)
    _until(app, lambda: len(win.log.capture) > seen and win.text.get("1.0", "end") != shown)
    after = _save_as(app, monkeypatch, tmp_path / "after.log")
    assert "706#05" not in after and len(after.splitlines()) > seen


def test_save_once_a_connect_has_started_saves_the_monitored_frames_and_never_the_capture(
    app, bus, tmp_path, monkeypatch
):
    win = app.minimaster
    _listened_after_a_connection(app, bus)
    _stop_listening(app)
    monitored = win.log.candump_text()
    assert monitored and "706#05" not in monitored
    win.listen_box.invoke()  # monitor off: no frame of the new connection replaces what the pane shows
    release = _held_worker(app)
    app.connect()
    assert app._connecting
    monkeypatch.setattr("tkinter.filedialog.asksaveasfilename", lambda **k: str(tmp_path / "connecting.log"))
    win.save_dialog()
    assert (tmp_path / "connecting.log").read_text(encoding="ascii") == monitored
    release.set()
    _until(app, lambda: app.motor is not None, 10.0)
    assert _save_as(app, monkeypatch, tmp_path / "connected.log") == monitored


def test_a_diagnostics_export_while_connected_leaves_the_capture_out_and_unread(
    app, bus, tmp_path, monkeypatch
):
    _listen(app)
    capture = app.listen.state.capture
    bus.inject(0x706, b"\x05")
    _until(app, lambda: capture.total == 1)
    _stop_listening(app)
    _connect(app)
    zipped = []
    write = zipfile.ZipFile.write

    def recorded(z, filename, *args, **kwargs):
        zipped.append(str(filename))
        return write(z, filename, *args, **kwargs)

    monkeypatch.setattr(zipfile.ZipFile, "write", recorded)
    with zipfile.ZipFile(app.export_diagnostics(tmp_path / "connected.zip")) as z:
        assert [name for name in z.namelist() if name.startswith("listen/")] == []
        assert str(capture.file) not in z.read("info.txt").decode("utf-8")
        logged = "".join(z.read(name).decode("utf-8") for name in z.namelist() if name.startswith("logs/"))
    assert f"listen ended reason='closed by user' file={str(capture.file)!r}" in logged
    assert zipped and str(capture.file) not in zipped

    app.disconnect()
    _until(app, app.worker.idle)
    with zipfile.ZipFile(app.export_diagnostics(tmp_path / "disconnected.zip")) as z:
        assert f"listen/{capture.file.name}" in z.namelist()


def test_screen_lines_show_every_kind_of_frame():
    from dexmart.busrecord import BusRecord
    from dexmart_hmi.listen_mode import screen_line

    t = time.mktime((2026, 12, 10, 14, 30, 15, 0, 0, -1)) + 0.123
    assert screen_line(BusRecord.from_wire(0x186, 2, b"\x01\x02", t)) == "14:30:15.123  RX  186#01 02"
    assert screen_line(BusRecord.from_wire(EFF_FLAG | 0x123, 0, b"", t)) == "14:30:15.123  RX  00000123#"
    assert screen_line(BusRecord.from_wire(RTR_FLAG | 0x606, 8, b"", t)) == "14:30:15.123  RX  606#R8"
    error = BusRecord.from_wire(ERR_FLAG | 0x204, 8, bytes.fromhex("0010000000008000"), t)
    assert screen_line(error) == "14:30:15.123  ERR  rx-passive tec=128 rec=0"


def test_screen_lines_show_the_frames_and_the_other_bytes_of_a_serial_line():
    from dexmart.serialrecord import SerialRecord
    from dexmart_hmi.listen_mode import screen_line

    t = time.mktime((2026, 12, 10, 14, 30, 15, 0, 0, -1)) + 0.123
    assert screen_line(SerialRecord(t, True, READ[:6])) == "14:30:15.123  RTU  11 03 80 00 00 05"
    assert screen_line(SerialRecord(t, False, b"\x00\xff")) == "14:30:15.123  RAW  00 FF"


def test_every_refusal_has_a_text_in_both_languages():
    from dexmart_hmi.i18n import set_lang
    from dexmart_hmi.listen_mode import refusal_text

    for lang in ("en", "zh_TW"):
        set_lang(lang)
        texts = [refusal_text(ListenRefused(reason, "the detail")) for reason in Refusal]
        assert len(set(texts)) == len(Refusal) and all("the detail" in text for text in texts)
        assert [text.isascii() for text in texts] == [lang == "en"] * len(Refusal)


def test_every_way_a_capture_ends_has_a_text_in_both_languages():
    from dexmart_hmi.i18n import set_lang
    from dexmart_hmi.listen_mode import ended_text

    for lang in ("en", "zh_TW"):
        set_lang(lang)
        texts = [ended_text(ended) for ended in Ended]
        assert len(set(texts)) == len(Ended)
        assert [text.isascii() for text in texts] == [lang == "en"] * len(Ended)
