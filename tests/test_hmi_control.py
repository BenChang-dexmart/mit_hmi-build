# ruff: noqa: F811  (fixtures from test_hmi are also test arguments)

import threading
import time
import tkinter
from types import SimpleNamespace

import pytest
from test_hmi import (  # noqa: F401
    ALM_RST,
    FWD,
    X0,
    _connect,
    _download_count,
    _drive,
    _drive_info,
    _enable_mode,
    _group,
    _hold,
    _hold_the_stop_thread,
    _hold_worker,
    _jg_sent,
    _md_jog_ready,
    _minimaster_holds_node_6,
    _mit_enable,
    _mit_stop,
    _multidrive_frame,
    _net_io,
    _net_io_writes,
    _net_io_x_download,
    _page,
    _pump,
    _queued_minimaster_fc,
    _quiet,
    _ready,
    _recorder,
    _run_list,
    _set,
    _start_a_stop_thread,
    _until,
    _x_on,
    app,
    cia,
    multi,
)

from dexmart import multidrive
from dexmart.errors import (
    SafetyError,
    SdoTimeoutError,
    TransportError,
)
from dexmart.motor import NET_IO_X
from dexmart_hmi.minimaster import Holder, ListState


def test_advanced_tools_ask_first_and_send_the_reset_commands(app, monkeypatch):
    from dexmart_hmi.app import AdvancedDialog

    warned, asked, answer = [], [], [False]
    monkeypatch.setattr("tkinter.messagebox.showwarning", lambda title, text, **k: warned.append(text))
    monkeypatch.setattr(
        "tkinter.messagebox.askyesno", lambda title, text, **k: asked.append(text) or answer[0]
    )
    _connect(app)
    drive = _drive(app)
    dialog = AdvancedDialog(app, app)
    for button in dialog.tools:
        button.invoke()  # answered no: nothing is sent
    _pump(app, 0.5)
    assert len(asked) == 5 and not drive.maintenance and app.access_level == 0
    monkeypatch.setattr(app.netio.page, "motion_on", lambda: True)
    dialog.tools[0].invoke()  # a Net IO run input is on: no reset under it
    assert "全部取消" in warned[-1] and len(asked) == 5
    monkeypatch.setattr(app.netio.page, "motion_on", lambda: False)
    answer[0] = True
    asked.clear()
    for button in dialog.tools:  # no access level is needed, as in A_HMI
        button.invoke()
        _pump(app, 0.3)
    _until(app, lambda: len(drive.maintenance) == 5)
    assert drive.maintenance == [0x0020, 0x0021, 0x0022, 0x0025, 0x0026]
    assert len(asked) == 5 and all(a.startswith("Node 6") for a in asked)
    dialog.destroy()


def test_access_level_goes_to_every_free_drive_and_one_failure_does_not_stop_the_rest(multi, monkeypatch):
    drives = multi.controller.transport.drives
    multi.set_access_level(3)
    multi.send_access_level()
    _until(multi, lambda: drives[6].access_level == 3 and drives[7].access_level == 3)
    monkeypatch.setattr(
        multi,
        "control_holder",
        lambda m=None: Holder.MIT if m is multi.controller.motors[6] else None,
    )
    drives[7].inject = "sdo_abort"  # a firmware without the object: logged, no box, no note
    multi.set_access_level(0)
    multi.send_access_level()
    _pump(multi, 1.0)
    assert drives[6].access_level == 3 and drives[7].access_level == 3  # 6 is under control, 7 refused
    assert "沒有寫入驅動器" not in multi.status_label.cget("text")
    monkeypatch.setattr(multi, "control_holder", lambda m=None: None)

    def broken(level):
        raise RuntimeError("no answer")

    monkeypatch.setattr(multi.controller.motors[6], "write_access_level", broken)
    multi.send_access_level()
    _until(multi, lambda: drives[7].access_level == 0)  # node 6 failed first: node 7 still gets it
    _until(multi, lambda: "Node 6：存取等級沒有寫入驅動器" in multi.status_label.cget("text"))


def test_uart_link_reads_parameters_and_refuses_can_only_tools(app, monkeypatch):
    warnings = []
    monkeypatch.setattr("tkinter.messagebox.showwarning", lambda *a, **k: warnings.append(a))
    app.settings.update(backend="mock-uart", channel="mock", nodes="9", rs485=False, slave=200)  # id 17
    app.open_cia402()  # left open from before the connection
    _connect(app)
    assert not app.cia402.page.visible and not app.cia402.winfo_viewable()  # closed: it would poll 6041h
    assert app.motor.node == 9 and not app.controller.can_frames  # node from the drive's 09-19
    assert "mock-uart" in app.conn_text.cget("text")
    m = app.motor
    assert m.read_raw("01-11", "eep") == app.controller.transport._port.drive.eep[(1, 11)]
    assert app.controller.transport.slave == 17
    app.open_mit()
    app.open_cia402()
    assert len(warnings) == 2 and all("CAN" in w[1] for w in warnings)
    assert not app.mit.winfo_viewable()
    app.emergency_stop()
    assert "UART" in app.status_label.cget("text")
    info = _drive_info(app)
    assert "Device name" in info and "1001h" not in info
    drive = app.controller.transport._port.drive
    monkeypatch.setattr(app, "confirm", lambda *a, **k: True)
    notes = []
    monkeypatch.setattr(app, "note", lambda text, *a: notes.append(text))
    app.pages["monitor"].clear_history()
    _until(app, lambda: notes)
    assert drive.maintenance[-2:] == [0x22, 0x26]


def test_uart_multidrive_minimaster_and_dtr(app, monkeypatch):
    errors = []
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda *a, **k: errors.append(a))
    app.settings.update(backend="mock-uart", channel="mock", nodes="6")
    _connect(app)
    serial = app.controller.transport._port
    monkeypatch.setattr(app, "confirm", lambda *a, **k: True)
    page = app.md_window.page
    row = page.rows[0]
    assert row["node"].get() == "6"
    labels = [label for _n, label in page.commands]
    row["cmd"].set(labels[[n for n, _l in page.commands].index("SVON")])
    page.send_commands()
    _until(app, lambda: not page._busy)
    assert not errors and serial.broadcasts[-1].hex(" ") == "00 65 01 06 06 00 00 00 00"
    assert page.driven == {6}
    app.md_window._close()  # FREE to what it drove
    assert serial.broadcasts[-1].hex(" ") == "00 65 01 06 05 00 00 00 00" and not page.driven
    mm = app.minimaster
    mm.show()
    mm.entry.set("FF 06 01 0A 00 02")  # a write: refused
    mm.send_frame()
    assert errors and "FC3" in errors[-1][1]
    mm.entry.set("FF 03 80 00 00 05")
    mm.send_frame()
    _until(app, lambda: "RX" in mm.text.get("1.0", "end"))
    assert "TX  FF 03 80 00 00 05 B9 D7" in mm.text.get("1.0", "end") and "RX  FF 03 0A" in mm.text.get(
        "1.0", "end"
    )
    app.reset_node()
    _until(app, lambda: serial.dtr_pulses == 1)


def test_uart_minimaster_whitelist_reads_what_the_line_reads():
    from dexmart_hmi.minimaster import parse_uart, plan_uart

    for text in (":006502010500890:1106071500646900", ":1103800000056a", ":110380000005 67"):
        with pytest.raises(ValueError):
            plan_uart(parse_uart(text, False, True)[1])
    frame, body = parse_uart(":11038000000567", False, True)
    assert plan_uart(body)
    with pytest.raises(ValueError):
        plan_uart(parse_uart("00 03 80 00 00 05", True, False)[1])  # FC3 to everyone


def test_uart_multidrive_frees_every_driven_subid_and_keeps_failures(app, monkeypatch):
    errors = []
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda *a, **k: errors.append(a))
    app.settings.update(backend="mock-uart", channel="mock", nodes="6")
    _connect(app)
    serial = app.controller.transport._port
    page = app.md_window.page
    page.driven = set(range(1, 11))
    page.close_stop()
    assert [b[2] for b in serial.broadcasts[-2:]] == [8, 2] and not page.driven and not errors
    page.driven = {3}
    monkeypatch.setattr(
        app.controller.transport, "send_raw", lambda *a, **k: (_ for _ in ()).throw(OSError("gone"))
    )
    page.close_stop()
    assert page.driven == {3} and errors


def test_uart_multidrive_motion_needs_the_control_gate(app, monkeypatch):
    """Review 2026-11-13: the broadcast went out for a drive the SDK refuses to control."""
    from dataclasses import replace

    errors = []
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda *a, **k: errors.append(a))
    app.settings.update(backend="mock-uart", channel="mock", nodes="6")
    _connect(app)
    serial = app.controller.transport._port
    monkeypatch.setattr(app, "confirm", lambda *a, **k: True)
    monkeypatch.setattr(app.motor, "_driver", replace(app.motor.driver, has_ddi2=False))
    page = app.md_window.page
    names = [n for n, _l in page.commands]
    page.rows[0]["cmd"].set(page.commands[names.index("SVON")][1])
    page.send_commands()
    _until(app, lambda: not page._busy)
    assert errors and not serial.broadcasts and not page.driven
    page.rows[0]["cmd"].set(page.commands[names.index("FREE")][1])  # a stop passes every gate
    page.send_commands()
    _until(app, lambda: serial.broadcasts)


def test_uart_minimaster_stop_does_not_wait_for_the_worker(app):
    app.settings.update(backend="mock-uart", channel="mock", nodes="6")
    _connect(app)
    serial = app.controller.transport._port
    release = threading.Event()
    app.worker.submit(release.wait, lambda _r: None, lambda _r: None)
    try:
        mm = app.minimaster
        mm.show()
        mm.entry.set("00 65 01 06 05 00 00 00 00")  # FREE to SubID 6
        mm.send_frame()
        assert serial.broadcasts[-1:] == [bytes.fromhex("006501060500000000")]  # sent before the job ends
    finally:
        release.set()


def test_net_io_all_off_survives_the_emergency_stop(multi, monkeypatch):
    """全部取消 went the way of a motion send: dropped from the queue or refused once Esc was pressed."""
    _quiet(monkeypatch, multi)
    page, drive = _net_io(multi, {(9, 1): 1}, x=1)  # X0 = FWD, on in the drive
    assert page.motion_on()
    gate = threading.Event()
    multi.worker.submit(lambda: gate.wait(2.0))  # a slow job ahead (a parameter page read)
    page.all_off()
    multi.emergency_stop()
    gate.set()
    _until(multi, lambda: drive.od[(0x3014, 0)] == 0)
    _until(multi, lambda: not page.motion_on())


def test_net_io_all_off_is_not_queued_behind_the_worker(multi, monkeypatch):
    _quiet(monkeypatch, multi)
    page, drive = _net_io(multi, {(9, 1): 1}, x=1)
    gate = threading.Event()
    multi.worker.submit(lambda: gate.wait(5.0))
    try:
        page.all_off()
        assert not any(v.get() for v in page.x_vars)
        _until(multi, lambda: drive.od[(0x3014, 0)] == 0, timeout=4.0)
    finally:
        gate.set()


def test_net_io_read_after_a_send_does_not_retick_x_behind_all_off(multi, monkeypatch):
    """The re-read after X = 1 lands after 全部取消 cleared the ticks: X0 stays unticked, so a second
    送出訊號 does not queue X = 1 behind the 0."""
    _quiet(monkeypatch, multi)
    page, drive = _net_io(multi, {(9, 1): 1}, x=0)
    m = page.motor
    read_gate, read = threading.Event(), m.read_net_io

    def slow_read():
        if drive.od[(0x3014, 0)]:
            read_gate.wait(2.0)
        return read()

    monkeypatch.setattr(m, "read_net_io", slow_read)
    page.x_vars[0].set(True)
    page.write()
    _until(multi, lambda: drive.od[(0x3014, 0)] == 1 and not page._sending)
    written = _net_io_writes(monkeypatch, m)
    off_gate = _hold_the_stop_thread(monkeypatch, m)
    try:
        page.all_off()
        read_gate.set()
        _until(multi, lambda: page._drive_x == 1)
        assert not page.x_vars[0].get() and page.pending_bits() == {0}
        page.write()
    finally:
        off_gate.set()
    _until(multi, lambda: not page._sending and not multi.stopping() and page._drive_x == 0)
    assert drive.od[(0x3014, 0)] == 0 and 1 not in written


def test_net_io_send_on_its_way_counts_as_motion(multi, monkeypatch):
    """The axis and the language stay while a send is queued: the window would show another axis."""
    _quiet(monkeypatch, multi)
    page, drive = _net_io(multi, {(9, 1): 1}, x=0)
    gate = threading.Event()
    multi.worker.submit(lambda: gate.wait(2.0))
    page.x_vars[0].set(True)
    page.write()
    assert page.motion_on()
    multi.select_axis(7)
    assert multi.motor.node == 6
    gate.set()
    _until(multi, lambda: drive.od[(0x3014, 0)] == 1 and not page._sending)
    _until(multi, lambda: page._drive_x == 1)
    multi.set_language("en")  # refused: the rebuilt window would not know X0 is on
    _pump(multi, 0.3)
    assert multi.netio.page is page and page.motion_on()


def test_net_io_all_off_refuses_a_send_queued_before_it(multi, monkeypatch):
    _quiet(monkeypatch, multi)
    page, drive = _net_io(multi, {(9, 1): 1}, x=0)  # X0 = FWD
    written = _net_io_writes(monkeypatch, page.motor)
    gate = threading.Event()
    multi.worker.submit(lambda: gate.wait(2.0))
    page.x_vars[0].set(True)
    page.write()
    page.all_off()
    gate.set()
    _until(multi, lambda: not page._sending)
    assert written == [0] and drive.od[(0x3014, 0)] == 0


def test_emergency_stop_unticks_x_of_a_send_it_cancelled(multi, monkeypatch):
    _quiet(monkeypatch, multi)
    page, drive = _net_io(multi, {(9, 1): 1, (9, 4): 8}, x=0)  # X0 = FWD, X3 = ALM-RST
    written = _net_io_writes(monkeypatch, page.motor)
    gate = threading.Event()
    multi.worker.submit(lambda: gate.wait(2.0))
    page.x_vars[0].set(True)
    page.write()
    multi.emergency_stop()
    gate.set()
    _until(multi, lambda: not page._sending)
    _pump(multi, 0.3)
    assert not page.x_vars[0].get()
    page.x_vars[3].set(True)
    page.write()
    _until(multi, lambda: not page._sending)
    assert written == [8] and drive.od[(0x3014, 0)] == 8


def test_emergency_stop_unticks_x_at_once_after_a_send_landed(multi, monkeypatch):
    _quiet(monkeypatch, multi)
    page, drive = _net_io(multi, {(9, 1): 1, (9, 4): 8}, x=0)
    page.x_vars[0].set(True)
    page.write()
    _until(multi, lambda: drive.od[(0x3014, 0)] == 1 and not page._sending)
    multi.emergency_stop()
    assert not any(v.get() for v in page.x_vars)


def test_emergency_stop_during_the_read_after_a_send_keeps_x_unticked(multi, monkeypatch):
    """Esc while the re-read after X = 1 is on the worker (3014h read, 09-xx not yet): that read ends
    after Esc unticked X0 and must not tick it again, or ALM-RST + 送出訊號 would send FWD again."""
    _quiet(monkeypatch, multi)
    page, drive = _net_io(multi, {(9, 1): FWD, (9, 4): ALM_RST}, x=0)
    m = page.motor
    read = m.read_net_io
    in_read, read_gate, stops_read_gate = threading.Event(), threading.Event(), threading.Event()

    def gated():
        x, y = read()
        if x == X0:
            in_read.set()
            read_gate.wait(2.0)
        else:
            stops_read_gate.wait(2.0)
        return x, y

    monkeypatch.setattr(m, "read_net_io", gated)
    page.x_vars[0].set(True)
    page.write()
    _until(multi, in_read.is_set)
    assert drive.od[(0x3014, 0)] == 1
    multi.emergency_stop()
    read_gate.set()
    _until(multi, lambda: page._drive_x == 1)
    try:
        assert not page.x_vars[0].get() and page.pending_bits() == {0}
    finally:
        stops_read_gate.set()


def test_emergency_stop_after_the_send_check_refuses_the_first_net_io_write(multi, monkeypatch):
    """Esc lands after 送出訊號 passed the window's stop check and before the motor's write: X was never
    written this session, so the stop has no X = 0 to send; the write itself must not go out."""
    _quiet(monkeypatch, multi)
    page, drive = _net_io(multi, {(9, 1): FWD}, x=0)
    m = page.motor
    assert not m._net_io_written
    reached, write = threading.Event(), m.write_net_io

    def past_the_check(x, **kw):
        reached.set()
        write(x, **kw)

    monkeypatch.setattr(m, "write_net_io", past_the_check)
    sent = len(multi.controller.transport.sent)
    with m._op_lock:
        page.x_vars[0].set(True)
        page.write()
        _until(multi, reached.is_set)
        _pump(multi, 0.2)
        multi.emergency_stop()
        _until(multi, lambda: not multi.stopping())
    _until(multi, lambda: not page._sending)
    x_downloads = [
        f
        for f in multi.controller.transport.sent[sent:]
        if f.can_id == 0x606 and f.data[0] >> 5 == 1 and f.data[1:3] == b"\x14\x30"
    ]
    assert [int.from_bytes(f.data[4:6], "little") for f in x_downloads] == []
    assert drive.od[(0x3014, 0)] == 0 and not page.x_vars[0].get()


def test_net_io_waits_for_the_emergency_stop_to_clear_x(multi, monkeypatch):
    """Esc bumps the stop before the stop thread writes X = 0. A 重新讀取 in between reads X0 = 1 and
    must not tick it, and ALM-RST + 送出訊號 must not go out (it would send FWD again)."""
    _quiet(monkeypatch, multi)
    page, drive = _net_io(multi, {(9, 1): FWD, (9, 4): ALM_RST}, x=0)
    m = page.motor
    page.x_vars[0].set(True)
    page.write()
    _until(multi, lambda: drive.od[(0x3014, 0)] == 1 and not page._sending and page._drive_x == 1)
    written = _net_io_writes(monkeypatch, m)
    reads, read = [], m.read_net_io
    monkeypatch.setattr(m, "read_net_io", lambda: reads.append(None) or read())
    off_gate, logic = threading.Event(), m._net_io_logic

    def held_logic():
        if m._session.is_stopping(m.node):
            off_gate.wait(3.0)
        return logic()

    monkeypatch.setattr(m, "_net_io_logic", held_logic)
    multi.emergency_stop()
    try:
        page.refresh()
        _until(multi, lambda: reads)
        _pump(multi, 0.3)
        assert drive.od[(0x3014, 0)] == 1 and page._drive_x == 1
        assert not page.x_vars[0].get() and page.pending_bits() == {0}
        page.x_vars[3].set(True)
        page.write()
        _until(multi, lambda: not page._sending)
        assert written == []
    finally:
        off_gate.set()
    _until(multi, lambda: drive.od[(0x3014, 0)] == 0)
    _until(multi, lambda: page._drive_x == 0 and not page.motion_on())
    assert written == [] and not page.x_vars[0].get()


def test_net_io_send_clicked_during_the_emergency_stop_is_refused_at_the_click(multi, monkeypatch):
    _quiet(monkeypatch, multi)
    page, drive = _net_io(multi, {(9, 1): FWD, (9, 4): ALM_RST}, x=0)
    m = page.motor
    page.x_vars[0].set(True)
    page.write()
    _until(multi, lambda: drive.od[(0x3014, 0)] == 1 and not page._sending and page._drive_x == 1)
    written = _net_io_writes(monkeypatch, m)
    off_gate, logic = threading.Event(), m._net_io_logic

    def held_logic():
        if m._session.is_stopping(m.node):
            off_gate.wait(3.0)
        return logic()

    monkeypatch.setattr(m, "_net_io_logic", held_logic)
    monkeypatch.setattr(multi, "mit_active", lambda: True)
    multi.emergency_stop()
    gate = threading.Event()
    multi.worker.submit(lambda: gate.wait(3.0))
    try:
        page.x_vars[3].set(True)
        page.write()
        assert not page._sending and "Net IO" in multi.status_label.cget("text")
    finally:
        off_gate.set()
    _until(multi, lambda: not multi.stopping())
    gate.set()
    _until(multi, lambda: not page._sending and page._drive_x == 0)
    assert written == [] and drive.od[(0x3014, 0)] == 0


def test_net_io_all_off_is_not_queued_behind_the_reads_of_sends_it_superseded(multi, monkeypatch):
    import dexmart_hmi.net_io_page as pages_mod

    _quiet(monkeypatch, multi)
    page, drive = _net_io(multi, {(9, 1): FWD}, x=0)
    m = page.motor
    events: list = []
    real, write = pages_mod._net_io_params, m._write_net_io
    monkeypatch.setattr(pages_mod, "_net_io_params", lambda mm: events.append("read") or real(mm))
    monkeypatch.setattr(m, "_write_net_io", lambda x, *a, **kw: events.append(x) or write(x, *a, **kw))
    gate = threading.Event()
    multi.worker.submit(lambda: gate.wait(2.0))
    page.x_vars[0].set(True)
    for _ in range(3):
        page.write()
    try:
        page.all_off()
        _until(multi, lambda: 0 in events)
        assert events[0] == 0 and drive.od[(0x3014, 0)] == 0
    finally:
        gate.set()
    _until(multi, lambda: not page._sending)
    assert events.count(0) == 1 and 1 not in events


def test_net_io_send_refused_by_mit_disable_unticks_x(multi, monkeypatch):
    _quiet(monkeypatch, multi)
    page, drive = _net_io(multi, {(9, 1): FWD, (9, 4): ALM_RST}, x=0)
    m = page.motor
    written = _net_io_writes(monkeypatch, m)
    read_gate, read = threading.Event(), m.read_net_io

    def held_read():
        read_gate.wait(3.0)
        return read()

    gate = threading.Event()
    multi.worker.submit(lambda: gate.wait(2.0))
    page.x_vars[0].set(True)
    page.write()
    multi.mit.page.disable()
    monkeypatch.setattr(m, "read_net_io", held_read)
    gate.set()
    try:
        _until(multi, lambda: not page._sending)
        assert not page.x_vars[0].get()
        page.x_vars[3].set(True)
        page.write()
    finally:
        read_gate.set()
    _until(multi, lambda: not page._sending)
    assert written == [8] and drive.od[(0x3014, 0)] == 8


@pytest.mark.parametrize("stop", ["disable", "close", "trip"])
def test_net_io_send_queued_before_a_mit_group_stop_is_refused(multi, monkeypatch, stop):
    _quiet(monkeypatch, multi)
    page, drive = _net_io(multi, {(9, 1): FWD}, x=0)
    written = _net_io_writes(monkeypatch, page.motor)
    gate = threading.Event()
    multi.worker.submit(lambda: gate.wait(2.0))
    page.x_vars[0].set(True)
    page.write()
    group = multi.mit_group
    streamer = SimpleNamespace(error=OSError("link") if stop == "trip" else None, running=True, sent=1)
    streamer.stop = lambda: None
    monkeypatch.setattr(group.page, "group", {7: (multi.controller.motors[7], streamer)})
    {"disable": group.page.disable, "close": group._close, "trip": group.page._tick}[stop]()
    gate.set()
    _until(multi, lambda: not page._sending)
    assert written == [] and drive.od[(0x3014, 0)] == 0


@pytest.mark.parametrize("stop", ["single", "disable", "close", "trip"])
def test_mit_disable_switches_off_the_net_io_inputs_after_its_fd(multi, monkeypatch, stop):
    """Bench 2026-11-16: a Net IO FWD kept turning through five FDs. MIT Disable also writes X = 0."""
    page, drive, m = _x_on(multi, monkeypatch, {(9, 1): FWD})
    sent = len(multi.controller.transport.sent)
    _mit_stop(multi, monkeypatch, m, stop)
    _until(multi, lambda: drive.od[(0x3014, 0)] == 0)
    frames = multi.controller.transport.sent[sent:]
    fd = [i for i, f in enumerate(frames) if f.can_id == m.node and f.data == b"\xff" * 7 + b"\xfd"]
    x0 = [
        i
        for i, f in enumerate(frames)
        if f.can_id == 0x600 + m.node and f.data[0] >> 5 == 1 and f.data[1:3] == b"\x14\x30"
    ]
    assert fd and x0 and fd[0] < x0[0]
    _until(multi, lambda: page._drive_x == 0 and not page.motion_on() and not page.x_vars[0].get())


def test_mit_disable_leaves_the_net_io_x_0_to_the_stop_thread(multi, monkeypatch):
    page, drive, m = _x_on(multi, monkeypatch, {(9, 1): FWD, (9, 4): ALM_RST})
    written = _net_io_writes(monkeypatch, m)
    gate = _hold_the_stop_thread(monkeypatch, m)
    monkeypatch.setattr(multi, "mit_active", lambda: True)
    t0 = time.monotonic()
    multi.mit.page.disable()
    try:
        assert time.monotonic() - t0 < 1.0 and multi.stopping() and drive.od[(0x3014, 0)] == 1
        page.x_vars[3].set(True)
        page.write()
        assert not page._sending and "Net IO" in multi.status_label.cget("text")
    finally:
        gate.set()
    _until(multi, lambda: drive.od[(0x3014, 0)] == 0 and not multi.stopping())
    assert written == []


@pytest.mark.parametrize("which", ["single", "group"])
def test_a_failed_mit_enable_switches_off_the_net_io_inputs(multi, monkeypatch, which):
    page, drive, m = _x_on(multi, monkeypatch, {(9, 1): FWD})

    def fc_lost(**kwargs):
        raise OSError("bus off")

    monkeypatch.setattr(m, "enable", fc_lost)
    if which == "single":
        multi.run(m.prepare)
        multi.mit.page.enable()
    else:
        multi.mit_group.show()
        multi.mit_group.page.rows[m.node]["on"].set(True)
        multi.mit_group.page.enable()
    _until(multi, lambda: drive.od[(0x3014, 0)] == 0 and not m._net_io_written)


@pytest.mark.parametrize("which", ["single", "group"])
def test_an_mit_enable_undone_by_a_disable_on_another_axis_switches_off_its_net_io(multi, monkeypatch, which):
    page, drive, m = _x_on(multi, monkeypatch, {(9, 1): FWD})
    gate, fc = threading.Event(), threading.Event()
    wait_state = m.wait_state

    def after_the_fc(*a, **k):
        fc.set()
        gate.wait(5.0)
        return wait_state(*a, **k)

    monkeypatch.setattr(m, "wait_state", after_the_fc)
    try:
        if which == "single":
            multi.run(m.prepare)
            multi.mit.page.enable()
            _until(multi, fc.is_set)
            _mit_stop(multi, monkeypatch, multi.controller.motors[7], "disable")
        else:
            multi.mit_group.show()
            multi.mit_group.page.rows[m.node]["on"].set(True)
            multi.mit_group.page.enable()
            _until(multi, fc.is_set)
            monkeypatch.setattr(multi.mit.page, "motor", multi.controller.motors[7])
            multi.mit.page.disable()
    finally:
        gate.set()
    _until(multi, lambda: drive.od[(0x3014, 0)] == 0 and not m._net_io_written)


def test_net_io_all_off_before_the_first_read_clears_an_x_this_session_wrote(multi, monkeypatch):
    page, drive, m = _x_on(multi, monkeypatch, {(9, 1): FWD})
    page._read_node = None
    page.all_off()
    _until(multi, lambda: drive.od[(0x3014, 0)] == 0 and not m._net_io_written)


def test_net_io_all_off_refused_under_inverted_logic_keeps_the_ticks_the_drive_has(multi, monkeypatch):
    _quiet(monkeypatch, multi)
    page, drive = _net_io(multi, {(9, 1): FWD, (9, 16): 1}, x=1)
    assert page._blocked and page.x_vars[0].get()
    page.all_off()
    _pump(multi, 0.3)
    assert page.x_vars[0].get() and drive.od[(0x3014, 0)] == 1


@pytest.mark.parametrize("which", ["single", "group"])
def test_an_mit_enable_cancelled_before_its_fc_switches_off_the_net_io_x_this_session_wrote(
    multi, monkeypatch, which
):
    page, drive, m = _x_on(multi, monkeypatch, {(9, 1): FWD})
    multi.run(m.prepare)
    _until(multi, lambda: not multi.worker.busy())
    gate, reached = _hold(monkeypatch, m, "prepare")
    try:
        _mit_enable(multi, which, nodes=(6, 7))
        _until(multi, reached.is_set)
        if which == "single":
            _mit_stop(multi, monkeypatch, multi.controller.motors[7], "disable")
        else:
            monkeypatch.setattr(multi.mit.page, "motor", multi.controller.motors[8])
            multi.mit.page.disable()
    finally:
        gate.set()
    _until(multi, lambda: not multi.mit_active() and not multi.worker.busy())
    _until(multi, lambda: drive.od[(0x3014, 0)] == 0 and not m._net_io_written)


@pytest.mark.parametrize("which", ["single", "group"])
def test_a_net_io_send_queued_behind_an_undone_mit_enable_does_not_follow_its_fd(multi, monkeypatch, which):
    _quiet(monkeypatch, multi)
    page, _drive = _net_io(multi, {(9, 1): FWD}, x=0)
    m = page.motor
    multi.run(m.prepare)
    _until(multi, lambda: not multi.worker.busy())
    events: list = []
    disable, write = m.disable, m._write_net_io

    def fd():
        events.append("FD")
        disable()

    def logged(x, *a, **kw):
        events.append(x)
        write(x, *a, **kw)

    monkeypatch.setattr(m, "disable", fd)
    monkeypatch.setattr(m, "_write_net_io", logged)
    gate, reached = _hold(monkeypatch, m, "wait_state")
    try:
        _mit_enable(multi, which)
        _until(multi, reached.is_set)
        if which == "single":
            _mit_stop(multi, monkeypatch, multi.controller.motors[7], "disable")
        else:
            monkeypatch.setattr(multi.mit.page, "motor", multi.controller.motors[7])
            multi.mit.page.disable()
        page.x_vars[0].set(True)
        page.write()
    finally:
        gate.set()
    _until(multi, lambda: not page._sending and not multi.worker.busy() and not multi.stopping())
    assert "FD" in events
    assert [e for e in events[events.index("FD") :] if e not in ("FD", 0)] == []


@pytest.mark.parametrize("which", ["single", "group"])
def test_a_net_io_click_after_an_undone_mit_enable_counted_its_stop_is_refused(multi, monkeypatch, which):
    _quiet(monkeypatch, multi)
    page, _drive = _net_io(multi, {(9, 1): FWD}, x=0)
    m = page.motor
    multi.run(m.prepare)
    _until(multi, lambda: not multi.worker.busy())
    events: list = []
    write = m._write_net_io
    monkeypatch.setattr(m, "_write_net_io", lambda x, *a, **kw: events.append(x) or write(x, *a, **kw))
    gate, reached = _hold(monkeypatch, m, "wait_state")
    fd_gate, fd_reached = _hold(monkeypatch, m, "disable")
    try:
        _mit_enable(multi, which)
        _until(multi, reached.is_set)
        if which == "single":
            _mit_stop(multi, monkeypatch, multi.controller.motors[7], "disable")
        else:
            monkeypatch.setattr(multi.mit.page, "motor", multi.controller.motors[7])
            multi.mit.page.disable()
        gate.set()
        assert fd_reached.wait(3.0)
        page.x_vars[0].set(True)
        page.write()
    finally:
        gate.set()
        fd_gate.set()
    _until(multi, lambda: not page._sending and not multi.worker.busy() and not multi.stopping())
    assert [x for x in events if x] == []
    _until(multi, lambda: not multi.net_io_stopping(m.node))
    page.x_vars[0].set(True)
    page.write()
    _until(multi, lambda: not page._sending and not multi.worker.busy())
    assert [x for x in events if x] == [1]


@pytest.mark.parametrize("which", ["single", "group"])
def test_a_failed_mit_enable_counts_the_net_io_stop_before_its_fd(multi, monkeypatch, which):
    _quiet(monkeypatch, multi)
    page, _drive = _net_io(multi, {(9, 1): FWD}, x=0)
    m = page.motor
    seen: list = []
    disable = m.disable
    monkeypatch.setattr(m, "disable", lambda: seen.append(multi.net_io_stopping(m.node)) or disable())

    def no_state(*a, **k):
        raise TimeoutError("no state")

    monkeypatch.setattr(m, "wait_state", no_state)
    _mit_enable(multi, which)
    _until(multi, lambda: seen and not multi.worker.busy())
    assert seen[0]


@pytest.mark.parametrize("which", ["single", "group"])
def test_an_mit_enable_cancelled_during_its_confirm_switches_off_the_net_io_x_this_session_wrote(
    multi, monkeypatch, which
):
    page, drive, m = _x_on(multi, monkeypatch, {(9, 1): FWD})

    def stopped_meanwhile(*a, **k):
        multi.stop_gen += 1
        return True

    monkeypatch.setattr(multi, "confirm", stopped_meanwhile)
    _mit_enable(multi, which)
    _until(multi, lambda: drive.od[(0x3014, 0)] == 0 and not m._net_io_written)


def test_net_io_all_off_before_the_first_read_opens_no_box(multi, monkeypatch):
    page, drive, m = _x_on(multi, monkeypatch, {(9, 1): FWD})
    boxes: list = []
    for name in ("showerror", "showwarning", "showinfo"):
        monkeypatch.setattr(f"tkinter.messagebox.{name}", lambda *a, **k: boxes.append(a))
    page._read_node = None
    page.all_off()
    assert boxes == [] and "Net IO" in multi.status_label.cget("text")
    _until(multi, lambda: drive.od[(0x3014, 0)] == 0 and not m._net_io_written and not multi.stopping())
    assert boxes == []


def test_mit_group_stop_after_a_disconnect_opens_no_fd_box(multi, monkeypatch):
    _quiet(monkeypatch, multi)
    m = multi.controller.motors[6]
    streamer = SimpleNamespace(error=None, running=False, sent=0, stop=lambda: None)
    multi.disconnect()
    _until(multi, lambda: not multi.worker.busy())
    boxes: list = []
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda *a, **k: boxes.append(a))
    multi.mit_group.page._stop_group({6: (m, streamer)})
    _pump(multi, 0.2)
    assert boxes == []


def test_mit_fd_after_a_disconnect_opens_no_fd_box(multi, monkeypatch):
    _quiet(monkeypatch, multi)
    m = multi.controller.motors[6]
    multi.disconnect()
    _until(multi, lambda: not multi.worker.busy())
    boxes: list = []
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda *a, **k: boxes.append(a))
    multi.mit.page._send_fd(m)
    _pump(multi, 0.2)
    assert boxes == []


def test_overlapping_net_io_stop_rollbacks_keep_the_axis_pending_until_both_end(multi):
    m = multi.controller.motors[6]
    multi.pend_net_io_stops([m])
    multi.pend_net_io_stops([m])
    multi.end_net_io_stops([m])
    assert multi.net_io_stopping(m.node)
    multi.end_net_io_stops([m])
    assert not multi.net_io_stopping(m.node)


@pytest.mark.parametrize("which", ["single", "group"])
def test_a_failed_mit_enable_whose_fd_step_raises_still_clears_the_net_io_x_and_ends_its_stop(
    multi, monkeypatch, which
):
    page, drive, m = _x_on(multi, monkeypatch, {(9, 1): FWD})
    monkeypatch.setattr(multi, "report_callback_exception", lambda *a: None)

    def no_state(*a, **k):
        raise TimeoutError("no state")

    def destroyed(*a, **k):
        raise tkinter.TclError("page destroyed")

    monkeypatch.setattr(m, "wait_state", no_state)
    if which == "single":
        monkeypatch.setattr(multi.mit.page, "_send_fd", destroyed)
    else:
        monkeypatch.setattr(multi.mit_group.page, "_stop_group", destroyed)
    _mit_enable(multi, which)
    _until(multi, lambda: drive.od[(0x3014, 0)] == 0 and not m._net_io_written and not multi.stopping())
    assert not multi.net_io_stopping(m.node)


def test_net_io_window_close_asks_no_box_while_mit_streams(multi, monkeypatch):
    _quiet(monkeypatch, multi)
    _net_io(multi, {(9, 1): FWD}, x=1)
    asked = []
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda *a, **k: asked.append(a) or True)
    monkeypatch.setattr(multi, "mit_active", lambda: True)
    multi.netio._close()
    multi.update()
    assert asked == [] and multi.netio.state() != "withdrawn"
    assert "Net IO" in multi.status_label.cget("text")


def test_net_io_send_refused_by_a_net_io_stop_clears_its_ticks(multi, monkeypatch):
    _quiet(monkeypatch, multi)
    page, drive = _net_io(multi, {(9, 1): FWD}, x=0)
    gate, stop_ends = threading.Event(), threading.Event()
    stop = threading.Thread(target=lambda: stop_ends.wait(5), daemon=True)
    multi.worker.submit(lambda: gate.wait(5.0))
    try:
        page.x_vars[0].set(True)
        page.write()
        multi.stop_written_net_io([page.motor])
        stop.start()
        multi.stop_threads = (*multi.stop_threads, stop)
        gate.set()
        _until(multi, lambda: not page._sending and not multi.worker.busy())
        _pump(multi, 0.2)
        assert drive.od[(0x3014, 0)] == 0 and not page.x_vars[0].get()
    finally:
        gate.set()
        stop_ends.set()


def test_net_io_send_refused_by_another_axis_stop_clears_its_ticks(multi, monkeypatch):
    _quiet(monkeypatch, multi)
    page, drive = _net_io(multi, {(9, 1): FWD}, x=0)
    gate = threading.Event()
    multi.worker.submit(lambda: gate.wait(5.0))
    ends = threading.Event()
    try:
        page.x_vars[0].set(True)
        page.write()
        ends = _start_a_stop_thread(multi)
        gate.set()
        _until(multi, lambda: not page._sending and not multi.worker.busy())
        _pump(multi, 0.2)
        assert drive.od[(0x3014, 0)] == 0 and not page.x_vars[0].get()
    finally:
        gate.set()
        ends.set()


def test_a_failed_mit_enable_whose_fd_also_failed_shows_the_cut_power_box_first(multi, monkeypatch):
    _quiet(monkeypatch, multi)
    m = multi.motor
    boxes = []
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda title, *a, **k: boxes.append(title))

    def lost(**kwargs):
        raise OSError("bus off")

    monkeypatch.setattr(m, "enable", lost)
    monkeypatch.setattr(m, "disable", lost)
    multi.run(m.prepare)
    multi.mit.page.enable()
    _until(multi, lambda: len(boxes) == 2)
    assert boxes == ["MIT", "Enable"]


def test_mit_disable_starts_the_net_io_stop_before_the_fd_failure_box(multi, monkeypatch):
    page, drive, m = _x_on(multi, monkeypatch, {(9, 1): FWD})
    gate = _hold_the_stop_thread(monkeypatch, m)
    boxes = []
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda *a, **k: boxes.append(multi.stopping()))

    def fd_lost():
        raise OSError("bus off")

    monkeypatch.setattr(m, "disable", fd_lost)
    multi.mit.page.disable()
    try:
        _until(multi, lambda: boxes)
        assert boxes == [True]
    finally:
        gate.set()
    _until(multi, lambda: drive.od[(0x3014, 0)] == 0)


def test_net_io_send_clicked_while_all_off_runs_is_refused_at_the_click(multi, monkeypatch):
    page, drive, m = _x_on(multi, monkeypatch, {(9, 1): FWD, (9, 4): ALM_RST})
    written = _net_io_writes(monkeypatch, m)
    gate = _hold_the_stop_thread(monkeypatch, m)
    monkeypatch.setattr(multi, "mit_active", lambda: True)
    gen = multi.stop_gen
    page.all_off()
    try:
        page.x_vars[3].set(True)
        page.write()
        assert not page._sending and "Net IO" in multi.status_label.cget("text")
    finally:
        gate.set()
    _until(multi, lambda: drive.od[(0x3014, 0)] == 0 and not multi.stopping())
    _until(multi, lambda: page._drive_x == 0)
    assert written == [] and multi.stop_gen == gen


def test_net_io_all_off_without_a_reply_blocks_writes_and_esc_resends_x_0(multi, monkeypatch):
    page, drive, m = _x_on(multi, monkeypatch, {(9, 1): FWD})
    ungated = m._sdo.write_u16

    def lost(index, sub, value, **kwargs):
        raise SdoTimeoutError("no reply")

    monkeypatch.setattr(m._sdo, "write_u16", lost)
    boxes = []
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda *a, **k: boxes.append(a))
    page.all_off()
    _until(multi, lambda: boxes and not multi.stopping())
    assert m._net_io_written and drive.od[(0x3014, 0)] == 1
    with pytest.raises(SafetyError, match="result unknown"):
        m.write_net_io(0, confirm=True)
    monkeypatch.setattr(m._sdo, "write_u16", ungated)
    multi.emergency_stop()
    _until(multi, lambda: drive.od[(0x3014, 0)] == 0 and not m._net_io_written)


def test_net_io_all_off_of_an_x_from_before_the_connection_refuses_where_09_16_changed(multi, monkeypatch):
    _quiet(monkeypatch, multi)
    page, drive = _net_io(multi, {(9, 1): FWD}, x=1)
    written = _net_io_writes(monkeypatch, page.motor)
    drive.ram[(9, 16)] = 1
    boxes = []
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda *a, **k: boxes.append(a))
    page.all_off()
    _until(multi, lambda: boxes and not multi.stopping())
    assert written == [] and drive.od[(0x3014, 0)] == 1 and "09-16" in str(boxes[0])


def test_net_io_all_off_of_an_x_from_before_the_connection_waits_for_a_09_16_write_and_refuses(
    multi, monkeypatch
):
    _quiet(monkeypatch, multi)
    page, drive = _net_io(multi, {(9, 1): FWD}, x=1)
    m = page.motor
    m.access_level = 3
    entered, gate, write = threading.Event(), threading.Event(), m._sdo_gated.write_u16

    def held(index, sub, value, **kwargs):
        if index == 0x303C + 9:
            entered.set()
            gate.wait(3.0)
        return write(index, sub, value, **kwargs)

    monkeypatch.setattr(m._sdo_gated, "write_u16", held)
    boxes = []
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda *a, **k: boxes.append(a))
    writer = threading.Thread(target=lambda: m.write_raw("09-16", 1, "ram"))
    writer.start()
    try:
        assert entered.wait(3.0)
        page.all_off()
        _pump(multi, 0.3)
    finally:
        gate.set()
        writer.join(5.0)
    _until(multi, lambda: boxes and not multi.stopping())
    assert drive.ram[(9, 16)] == 1 and drive.od[(0x3014, 0)] == 1 and "09-16" in str(boxes[0])


def test_net_io_all_off_refuses_a_multidrive_net_io_queued_for_that_node(multi, monkeypatch):
    _quiet(monkeypatch, multi)
    page, drive = _net_io(multi, {(9, 1): FWD}, x=0)
    drive.ram[(1, 11)] = 2
    multi.controller.nmt_start(6, confirm=True)
    md = multi.md_window.page
    md.rows[0]["cmd"].set(dict(md.commands)["NET_IO"])
    md.rows[0]["d2"].set("1")
    gate = threading.Event()
    multi.worker.submit(lambda: gate.wait(5.0))
    try:
        md.send_commands()
        page.all_off()
        _until(multi, lambda: not multi.stopping())
    finally:
        gate.set()
    _until(multi, lambda: not md._busy)
    assert [v for _n, v in drive.rpdo_log if v.get((0x3051, 1)) == 0x14] == []
    assert drive.od[(0x3014, 0)] == 0 and not page.motor._net_io_written


def test_net_io_all_off_before_the_first_read_still_refuses_a_queued_multidrive_net_io(multi, monkeypatch):
    _quiet(monkeypatch, multi)
    page, drive = _net_io(multi, {(9, 1): FWD}, x=0)
    page._read_node = None
    drive.ram[(1, 11)] = 2
    multi.controller.nmt_start(6, confirm=True)
    md = multi.md_window.page
    md.rows[0]["cmd"].set(dict(md.commands)["NET_IO"])
    md.rows[0]["d2"].set("1")
    gate = threading.Event()
    multi.worker.submit(lambda: gate.wait(5.0))
    try:
        md.send_commands()
        page.all_off()
    finally:
        gate.set()
    _until(multi, lambda: not md._busy)
    assert [v for _n, v in drive.rpdo_log if v.get((0x3051, 1)) == 0x14] == []
    assert drive.od[(0x3014, 0)] == 0


def test_multidrive_net_io_stop_refusal_goes_to_the_status_bar_while_mit_streams(multi, monkeypatch):
    _quiet(monkeypatch, multi)
    boxes = []
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda *a, **k: boxes.append(a))
    monkeypatch.setattr(multi, "mit_active", lambda: True)
    md = multi.md_window.page
    md.rows[0]["cmd"].set(dict(md.commands)["NET_IO"])
    md.rows[0]["d2"].set("1")
    ends = _start_a_stop_thread(multi)
    try:
        md.send_commands()
    finally:
        ends.set()
    assert boxes == [] and "Net IO" in multi.status_label.cget("text")


def test_mit_disable_unticks_the_net_io_window_of_its_axis_at_once(multi, monkeypatch):
    page, drive, m = _x_on(multi, monkeypatch, {(9, 1): FWD})
    gate = _hold_the_stop_thread(monkeypatch, m)
    try:
        multi.mit.page.disable()
        assert not page.x_vars[0].get()
    finally:
        gate.set()
    _until(multi, lambda: drive.od[(0x3014, 0)] == 0 and not multi.stopping())


def test_net_io_all_off_clears_an_x_whose_racing_send_ended_with_its_result_unknown(multi, monkeypatch):
    _quiet(monkeypatch, multi)
    page, drive = _net_io(multi, {(9, 1): FWD}, x=0)
    m = page.motor
    with m._net_io_lock:
        page.all_off()
        drive.od[(0x3014, 0)] = 1
        m._net_io_written = m._write_blocked = True
    _until(multi, lambda: not multi.stopping())
    assert drive.od[(0x3014, 0)] == 0 and not m._net_io_written


def test_a_net_io_stop_that_fails_while_another_axis_streams_mit_goes_to_the_status_bar(multi, monkeypatch):
    page, drive = _net_io(multi, {(9, 1): FWD}, x=1)
    group, asked = _group(multi, monkeypatch, nodes=(7,))
    group.enable()
    _until(multi, lambda: not group._enabling)
    asked.clear()
    drive.ram[(9, 16)] = 1
    page.all_off()
    _until(multi, lambda: not multi.stop_threads)
    assert asked == [] and "09-16" in multi.status_label.cget("text")
    assert 7 in group.group and drive.od[(0x3014, 0)] == 1
    group.disable()


@pytest.mark.parametrize("cia402", [True, False])
def test_a_failed_stop_box_stays_modal_only_on_a_cia402_axis_while_mit_streams(multi, monkeypatch, cia402):
    boxes = []
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda title, *a, **k: boxes.append(title))
    if cia402:
        multi.controller.motors[7].cia402()
    monkeypatch.setattr(multi.controller, "run_stops", lambda motors: {7: ["OSError: link down"]})
    multi.emergency_stop()
    monkeypatch.setattr(multi, "mit_active", lambda: True)
    _until(multi, lambda: not multi.stop_threads)
    _pump(multi, 0.2)
    assert boxes == (["緊急停止"] if cia402 else [])
    assert ("link down" in multi.status_label.cget("text")) is not cia402


@pytest.mark.parametrize("during_confirm", [False, True])
def test_mit_enable_is_refused_while_a_stop_thread_runs(multi, monkeypatch, during_confirm):
    _quiet(monkeypatch, multi)
    warned, ends = [], []
    monkeypatch.setattr(multi, "warn", lambda title, text, parent=None: warned.append(text))
    if during_confirm:
        monkeypatch.setattr(
            multi, "confirm", lambda *a, **k: ends.append(_start_a_stop_thread(multi)) or True
        )
    else:
        ends.append(_start_a_stop_thread(multi))
    multi.run(multi.motor.prepare)
    try:
        multi.mit.page.enable()
        _pump(multi, 0.3)
        assert warned == ["已按停止，未送出"] and not multi.mit.page.active()
        assert not any(d.enabled for d in multi.controller.transport.drives.values())
    finally:
        for e in ends:
            e.set()


@pytest.mark.parametrize("during_confirm", [False, True])
def test_mit_group_enable_is_refused_while_a_stop_thread_runs(multi, monkeypatch, during_confirm):
    page, _asked = _group(multi, monkeypatch)
    warned, ends = [], []
    monkeypatch.setattr(multi, "warn", lambda title, text, parent=None: warned.append(text))
    if during_confirm:
        monkeypatch.setattr(
            multi, "confirm", lambda *a, **k: ends.append(_start_a_stop_thread(multi)) or True
        )
    else:
        ends.append(_start_a_stop_thread(multi))
    try:
        page.enable()
        _pump(multi, 0.3)
        assert warned == ["已按停止，未送出"] and not page.active() and not page.group
        assert not any(d.enabled for d in multi.controller.transport.drives.values())
    finally:
        for e in ends:
            e.set()


@pytest.mark.parametrize("frame", ["606#2B14300001000000", "206#1400000100"])
def test_net_io_all_off_refuses_a_minimaster_net_io_x_queued_for_that_node(multi, monkeypatch, frame):
    rec = _recorder(multi, monkeypatch)
    page, drive = _net_io(multi, {(9, 1): FWD}, x=0, shown=False)
    drive.ram[(1, 11)] = 2
    multi.controller.nmt_start(6, confirm=True)
    page.motor.multidrive().prepare()
    multi.access_level = 3
    win = multi.minimaster
    reads = []
    real_logic = page.motor._net_io_logic
    monkeypatch.setattr(page.motor, "_net_io_logic", lambda: reads.append(1) or real_logic())
    gate = threading.Event()
    multi.worker.submit(lambda: gate.wait(5.0))
    try:
        win.send_frame(frame)
        page.all_off()
        _until(multi, lambda: not multi.stopping())
        reads.clear()
    finally:
        gate.set()
    _until(multi, lambda: not win.in_flight)
    assert "已按停止" in rec.errors.pop() and not reads
    assert [v for _n, v in drive.rpdo_log if v.get((0x3051, 1)) == 0x14] == []
    assert drive.od[(0x3014, 0)] == 0 and not page.motor.net_io_on


def test_minimaster_motion_frame_is_refused_without_a_confirm_while_a_stop_runs(multi, monkeypatch):
    rec = _recorder(multi, monkeypatch)
    _page, drive = _net_io(multi, {(9, 1): FWD}, x=0, shown=False)
    multi.access_level = 3
    gate = threading.Event()
    stop = threading.Thread(target=gate.wait, args=(5.0,), daemon=True)
    stop.start()
    multi.stop_threads = (*multi.stop_threads, stop)
    try:
        multi.minimaster.send_frame(_net_io_x_download(6, 1))
    finally:
        gate.set()
        stop.join(5.0)
    assert not rec.asked and "已按停止" in rec.errors.pop()
    assert drive.od[(0x3014, 0)] == 0


def test_minimaster_stop_again_runs_every_stop_when_one_fd_fails(multi, monkeypatch):
    from dexmart_hmi.minimaster import Send

    controller, win = multi.controller, multi.minimaster
    disabled, stopped = [], []

    def fd_fails():
        raise TransportError("CAN send failed")

    with monkeypatch.context() as patch, pytest.raises(SafetyError, match="CAN send failed"):
        patch.setattr(controller.motors[6], "disable", fd_fails)
        patch.setattr(controller.motors[7], "disable", lambda: disabled.append(7))
        patch.setattr(controller, "run_stops", lambda motors: stopped.append([m.node for m in motors]) or {})
        win._stop_again(controller, Send("motion", "x", lambda _s: None, (6, 7)), win.subids)
    assert disabled == [7] and stopped == [[6, 7]]


@pytest.mark.parametrize("window", ["minimaster", "multidrive"])
def test_rpdo_net_io_0_is_refused_under_inverted_09_16_logic(multi, monkeypatch, window):
    rec = _recorder(multi, monkeypatch)
    page, drive = _net_io(multi, {(9, 1): FWD, (9, 16): 1}, x=0, shown=False)
    drive.ram[(1, 11)] = 2
    multi.controller.nmt_start(6, confirm=True)
    page.motor.multidrive().prepare()
    multi.access_level = 3
    if window == "minimaster":
        multi.minimaster.send_frame("206#1400000000")
        _until(multi, lambda: rec.errors and not multi.minimaster.in_flight)
    else:
        md = multi.md_window.page
        md.rows[0]["cmd"].set(dict(md.commands)["NET_IO"])
        md.rows[0]["d2"].set("0")
        md.send_commands()
        _until(multi, lambda: rec.errors and not md._busy)
    assert "09-16" in rec.errors.pop()
    assert [v for _n, v in drive.rpdo_log if v.get((0x3051, 1)) == 0x14] == []


def test_net_io_all_off_keeps_a_looping_minimaster_command_list_from_setting_x_again(
    multi, monkeypatch, tmp_path
):
    rec = _recorder(multi, monkeypatch)
    page, drive = _net_io(multi, {(9, 1): FWD}, x=0, shown=False)
    multi.access_level = 3
    win = multi.minimaster
    path = tmp_path / "netio.CL"
    path.write_text(f"CMD {_net_io_x_download(6, 1)}\nDELAY 50\nCMD {_net_io_x_download(6, 0)}\nDELAY 50\n")
    win.cycle.set(True)
    _run_list(win, path)
    _until(multi, lambda: drive.od[(0x3014, 0)] == 1)
    page.all_off()
    _until(multi, lambda: not multi.stopping() and drive.od[(0x3014, 0)] == 0)
    end = time.monotonic() + 0.6
    while time.monotonic() < end:
        _pump(multi, 0.01)
        assert drive.od[(0x3014, 0)] == 0
    assert win.list_state is ListState.PAUSED and "已按停止" in rec.errors.pop()


@pytest.mark.parametrize("stop", ["all_off", "mit_disable"])
def test_net_io_stop_hands_a_minimaster_net_io_x_node_back_to_the_net_io_window(multi, monkeypatch, stop):
    rec = _recorder(multi, monkeypatch)
    page, drive = _net_io(multi, {(9, 1): FWD}, x=0, shown=False)
    multi.access_level = 3
    win, m = multi.minimaster, page.motor
    win.send_frame(_net_io_x_download(6, 1))
    _until(multi, lambda: drive.od[(0x3014, 0)] == 1 and not win.in_flight)
    assert multi.control_holder(m) is Holder.MINI_MASTER
    page.all_off() if stop == "all_off" else multi.stop_written_net_io([m])
    _until(multi, lambda: not multi.stopping() and drive.od[(0x3014, 0)] == 0)
    assert m.net_io_writer is None and multi.control_holder(m) is None
    page.refresh(m)
    _until(multi, lambda: not multi.worker.busy())
    page.x_vars[0].set(True)
    page.write()
    _until(multi, lambda: drive.od[(0x3014, 0)] == 1 and not multi.worker.busy())
    page.refresh(m)
    _until(multi, lambda: not multi.worker.busy() and not page._sending and page.motion_on())
    assert multi.control_holder(m) is None and not rec.errors


def test_net_io_stop_during_a_minimaster_net_io_x_download_leaves_no_hold(multi, monkeypatch):
    """Reviewer ca8026f R2: 全部取消 while Mini-Master's X = 1 download is in flight, its X = 0 after the send."""
    _recorder(multi, monkeypatch)
    page, drive = _net_io(multi, {(9, 1): FWD}, x=0, shown=False)
    multi.access_level = 3
    win, m = multi.minimaster, page.motor
    in_download, go_on, stop_may_run = threading.Event(), threading.Event(), threading.Event()
    download, net_io_off = m._download, m._net_io_off

    def held_download(index, sub, value, *args, **kwargs):
        if index == NET_IO_X and value:
            in_download.set()
            go_on.wait(3.0)
        return download(index, sub, value, *args, **kwargs)

    def late_net_io_off():
        stop_may_run.wait(3.0)
        return net_io_off()

    monkeypatch.setattr(m, "_download", held_download)
    monkeypatch.setattr(m, "_net_io_off", late_net_io_off)
    win.send_frame(_net_io_x_download(6, 1))
    _until(multi, in_download.is_set)
    page.all_off()
    go_on.set()
    _until(multi, lambda: not win.in_flight)
    stop_may_run.set()
    _until(multi, lambda: not multi.stopping() and drive.od[(0x3014, 0)] == 0)
    assert multi.control_holder(m) is None
    page.refresh(m)
    _until(multi, lambda: not multi.worker.busy())
    page.x_vars[0].set(True)
    page.write()
    _until(multi, lambda: drive.od[(0x3014, 0)] == 1 and not multi.worker.busy())
    page.refresh(m)
    _until(multi, lambda: not multi.worker.busy() and not page._sending and page.motion_on())
    assert multi.control_holder(m) is None


@pytest.mark.parametrize("zero_first", [True, False])
def test_net_io_window_x_after_a_minimaster_x_takes_the_node_from_minimaster(multi, monkeypatch, zero_first):
    """Gemini ca8026f #1A: the Net IO window writes X itself, no stop in between."""
    rec = _recorder(multi, monkeypatch)
    page, drive = _net_io(multi, {(9, 1): FWD}, x=0, shown=False)
    multi.access_level = 3
    win, m = multi.minimaster, page.motor
    win.send_frame(_net_io_x_download(6, 1))
    _until(multi, lambda: drive.od[(0x3014, 0)] == 1 and not win.in_flight)
    page.refresh(m)
    _until(multi, lambda: not multi.worker.busy() and not page._sending and page.motion_on())
    for x in (0, 1) if zero_first else (1,):
        page.x_vars[0].set(bool(x))
        page.write()
        _until(multi, lambda x=x: drive.od[(0x3014, 0)] == x and not multi.worker.busy())
    page.refresh(m)
    _until(multi, lambda: not multi.worker.busy() and not page._sending and page.motion_on())
    assert multi.control_holder(m) is None and not rec.errors


@pytest.mark.parametrize("window", ["multidrive", "mit_group", "net_io"])
def test_a_control_window_does_not_open_while_minimaster_holds_a_node(multi, monkeypatch, window):
    rec = _recorder(multi, monkeypatch)
    drive = multi.controller.transport.drives[6]
    drive.ram[(9, 1)] = FWD
    multi.access_level = 3
    mm = multi.minimaster
    mm.send_frame(_net_io_x_download(6, 1))
    _until(multi, lambda: drive.od[(0x3014, 0)] == 1 and not mm.in_flight)
    multi.access_level = 0
    win = {"multidrive": multi.md_window, "mit_group": multi.mit_group, "net_io": multi.netio}[window]
    win.show()
    _pump(multi, 0.2)
    assert win.state() == "withdrawn"
    assert any("Mini-Master" in w for w in rec.warnings + rec.errors)
    multi.emergency_stop()
    _until(multi, lambda: drive.od[(0x3014, 0)] == 0 and not multi.stopping())


@pytest.mark.parametrize("action", ["net_io_window", "configure", "language"])
def test_refusal_beside_a_minimaster_run_points_to_the_emergency_stop(multi, monkeypatch, action):
    rec = _minimaster_holds_node_6(multi, monkeypatch)
    multi.minimaster.stop_list()
    if action == "net_io_window":
        multi.netio.show()
        _pump(multi, 0.2)
        assert multi.netio.state() == "withdrawn"
    elif action == "configure":
        assert multi.refuse_while_controlled("Configure", multi.controller.motors[6])
    else:
        multi.set_language("en")
        _pump(multi, 0.2)
    text = rec.warnings[-1]
    assert "Esc" in text and "■" in text
    assert "在 Mini-Master 停止" not in text and "關閉該視窗" not in text


@pytest.mark.parametrize("action", ["net_io_window", "cia402_enable", "mit_enable", "mit_group_window"])
def test_no_other_control_path_starts_on_node_7_while_minimaster_holds_node_6(multi, monkeypatch, action):
    from dexmart import mit

    rec = _recorder(multi, monkeypatch)
    multi.select_axis(7)
    drive7 = multi.controller.transport.drives[7]
    if action == "cia402_enable":
        _ready(rec)
    rec = _minimaster_holds_node_6(multi, monkeypatch)
    asked, words = len(rec.asked), list(drive7.controlwords)
    if action == "net_io_window":
        multi.netio.show()
        _pump(multi, 0.2)
        assert multi.netio.state() == "withdrawn"
    elif action == "mit_group_window":
        multi.mit_group.show()
        _pump(multi, 0.2)
        assert multi.mit_group.state() == "withdrawn"
    elif action == "cia402_enable":
        _page(multi).do_enable()
        _pump(multi, 0.3)
        assert not multi.motor.cia402().enabled and drive7.controlwords == words
    else:
        multi.mit.page.enable()
        _pump(multi, 0.3)
        assert not multi.mit.page.active() and mit.ENTER_MOTOR_MODE not in drive7.mit_frames
    assert len(rec.asked) == asked
    assert any("Mini-Master" in w for w in rec.warnings + rec.errors)
    multi.emergency_stop()
    _until(multi, lambda: not multi.stopping())


@pytest.mark.parametrize("stop", ["FREE", "ISTOP"])
def test_minimaster_typed_stop_drops_a_jg_queued_before_it(app, monkeypatch, stop):
    """Codex 5bee864 (F2): the typed stop went out at once and the JG queued before it followed it."""
    rec, win, drive = _md_jog_ready(app, monkeypatch)
    gate = _hold_worker(app)
    try:
        win.send_frame("206#0A00003200")
        assert win.in_flight
        win.send_frame(_multidrive_frame(6, stop))
        gate.set()
        _until(app, lambda: not win.in_flight)
    finally:
        gate.set()
    _pump(app, 0.2)
    assert not _jg_sent(drive)
    assert drive.rpdo_log[-1][1].get((0x3051, 1)) == multidrive.code(stop)


def test_minimaster_typed_fd_drops_an_fc_queued_before_it(multi, monkeypatch):
    from dexmart import mit

    _rec, win, drive, m = _queued_minimaster_fc(multi, monkeypatch)
    gate = _hold_worker(multi)
    try:
        win.send_frame("006#FFFFFFFFFFFFFFFC")
        assert win.in_flight
        win.send_frame("006#FFFFFFFFFFFFFFFD")
        gate.set()
        _until(multi, lambda: not win.in_flight)
    finally:
        gate.set()
    _pump(multi, 0.2)
    assert mit.ENTER_MOTOR_MODE not in drive.mit_frames and not m.mit_on


def test_uart_minimaster_typed_free_drops_a_broadcast_queued_before_it(app, monkeypatch):
    _recorder(app, monkeypatch)
    app.settings.update(backend="mock-uart", channel="mock", nodes="6")
    _connect(app)
    app.access_level = 3
    serial = app.controller.transport._port
    mm = app.minimaster
    gate = _hold_worker(app)
    try:
        mm.entry.set("00 65 01 06 06 00 00 00 00")  # SVON to SubID 6
        mm.send_frame()
        assert mm.in_flight
        mm.entry.set("00 65 01 06 05 00 00 00 00")  # FREE
        mm.send_frame()
        gate.set()
        _until(app, lambda: not mm.in_flight)
    finally:
        gate.set()
    _pump(app, 0.2)
    sent = [b.hex(" ")[:14] for b in serial.broadcasts]
    assert "00 65 01 06 06" not in sent and sent[-1] == "00 65 01 06 05" and not mm.subids.full


def test_minimaster_command_list_runs_on_after_its_own_stop_line(app, monkeypatch, tmp_path):
    rec, win, drive = _md_jog_ready(app, monkeypatch)
    path = tmp_path / "jog.CL"
    free = _multidrive_frame(6, "FREE")
    path.write_text(
        f"CMD 206#0A00003200\nDELAY 50\nCMD {free}\nDELAY 50\nCMD 206#0A00003200\nDELAY 50\nCMD {free}\n"
    )
    _run_list(win, path)
    _until(app, lambda: win.list_state is ListState.LOADED)
    _pump(app, 0.2)
    assert not rec.errors and len(_jg_sent(drive)) == 2
    assert drive.rpdo_log[-1][1].get((0x3051, 1)) == multidrive.code("FREE")


def test_cia402_velocity_is_refused_while_minimaster_enabled_the_node(cia):
    """Codex 5bee864 (F3): Enable PV, Disable Voltage, Mini-Master enables; the page kept its velocity cap."""
    app = cia.app
    drive = _ready(cia)
    page = _page(app)
    _enable_mode(cia, "pv")
    page.do_disable_voltage()
    c = app.motor.cia402()
    _until(app, lambda: not c.enabled and not page._busy)
    app.access_level = 3
    mm = app.minimaster
    mm.send_frame("606#2B4060000F000000")  # Enable Operation
    _until(app, lambda: not mm.in_flight)
    assert c.enabled and mm.drives(), cia.errors
    app.access_level = 0
    before, velocity = _download_count(app, 6), drive.od.get((0x60FF, 0))
    app._note_until = 0.0
    _set(page.inputs["pv"], 100)
    page.do_setpoint()
    _pump(app, 0.3)
    assert _download_count(app, 6) == before and drive.od.get((0x60FF, 0)) == velocity
    assert "Mini-Master" in app.status_label.cget("text")
    app.emergency_stop()
    _until(app, lambda: not app.stopping())


@pytest.mark.parametrize("when", ["click", "confirm"])
@pytest.mark.parametrize("action", ["pv", "pt", "hm", "pp"])
def test_cia402_motion_sends_are_refused_beside_minimaster(cia, monkeypatch, action, when):
    app = cia.app
    _ready(cia)
    page = _page(app)
    _enable_mode(cia, action)
    mm = app.minimaster
    if when == "click":
        monkeypatch.setattr(mm, "drives", lambda: True)
    else:
        real = app.confirm

        def confirm(*a, **k):
            monkeypatch.setattr(mm, "drives", lambda: True)
            return real(*a, **k)

        monkeypatch.setattr(app, "confirm", confirm)
    before = _download_count(app, 6)
    app._note_until = 0.0
    if action == "pv":
        _set(page.inputs["pv"], 100)
        page.do_setpoint()
    elif action == "pt":
        _set(page.inputs["pt"], 10)
        page.do_setpoint()
    elif action == "hm":
        _set(page.inputs["hm"], 37)
        page.do_homing()
    else:
        _set(page.target, page.center)
        page.do_move()
    _pump(app, 0.3)
    assert _download_count(app, 6) == before and not page._tq_running
    assert "Mini-Master" in app.status_label.cget("text")
    monkeypatch.setattr(mm, "drives", lambda: False)
    page.do_disable_voltage()
    _until(app, lambda: not app.motor.cia402().enabled)


def test_mit_page_refuses_tau_above_the_drives_t_max_before_any_fc(app, monkeypatch):
    rec = _recorder(app, monkeypatch)
    _connect(app)
    page, drive = app.mit.page, _drive(app)
    drive.ram[(7, 25)] = 20  # MIT_TMax 2.0 Nm
    page.vars["tau"].set(3.0)
    page.enable()
    _until(app, lambda: not page._enabling)
    _pump(app, 0.3)
    from dexmart import mit

    shown = " ".join(map(str, rec.errors + rec.warnings)) + app.status_label.cget("text")
    assert [f for f in drive.mit_frames if f != mit.EXIT_MOTOR_MODE] == [] and "T_MAX" in shown


def test_mit_page_refuses_when_t_max_drops_while_the_enable_confirm_is_open(app, monkeypatch):
    rec = _recorder(app, monkeypatch)
    _connect(app)
    page, drive, m = app.mit.page, _drive(app), app.motor
    m.prepare()
    page.vars["tau"].set(3.0)

    def confirm_then_lower_t_max(title, text, motor=None, **k):
        drive.ram[(7, 25)] = 20  # MIT_TMax 2.0 Nm
        m.prepare()
        return True

    monkeypatch.setattr(app, "confirm", confirm_then_lower_t_max)
    page.enable()
    _pump(app, 0.3)
    from dexmart import mit

    shown = " ".join(map(str, rec.errors + rec.warnings)) + app.status_label.cget("text")
    assert [f for f in drive.mit_frames if f != mit.EXIT_MOTOR_MODE] == [] and "T_MAX" in shown
    assert not page.active()


def test_mit_page_stream_is_refused_while_minimaster_drives_the_node(app, monkeypatch):
    """Codex 5bee864 (F4): Mini-Master's FC cleared the trip latch, and Start Stream ran beside its run."""
    from dexmart import mit

    _recorder(app, monkeypatch)
    _connect(app)
    page, m, drive = app.mit.page, app.motor, _drive(app)
    app.run(m.prepare)
    page.enable()
    _until(app, lambda: page.streamer is not None and page.streamer.running)
    page.toggle_stream()
    _until(app, lambda: m.watchdog_tripped)
    app.access_level = 3
    mm = app.minimaster
    m.set_watchdog(1.0)
    mm.send_frame("006#FFFFFFFFFFFFFFFC")
    _until(app, lambda: not mm.in_flight and m.mit_on)
    assert mm.drives()
    app.access_level = 0
    frames = len(drive.mit_frames)
    app._note_until = 0.0
    page.toggle_stream()
    page.send_once()
    _pump(app, 0.3)
    assert page.streamer is None or not page.streamer.running
    assert [f for f in drive.mit_frames[frames:] if f != mit.EXIT_MOTOR_MODE] == []
    assert "Mini-Master" in app.status_label.cget("text")
    app.emergency_stop()
    _until(app, lambda: not app.stopping())


def test_minimaster_keeps_a_cia402_hold_its_unacknowledged_disable_voltage_left_on(cia, monkeypatch):
    """Failed-stop (c): the Disable Voltage SDO timed out, the SDK resent it unacknowledged and kept enabled;
    Mini-Master dropped its hold, so the CiA 402 window or another path could take the node."""
    app = cia.app
    _ready(cia)
    app.access_level = 3
    mm, m = app.minimaster, app.motor
    c = m.cia402()
    mm.send_frame("606#2B4060000F000000")
    _until(app, lambda: not mm.in_flight)
    assert c.enabled and mm.holds(m)
    real = m._sdo.write_u16

    def lost(index, sub, value, **kwargs):
        if (index, value) == (0x6040, 0):
            raise SdoTimeoutError("no reply")
        return real(index, sub, value, **kwargs)

    monkeypatch.setattr(m._sdo, "write_u16", lost)
    mm.send_frame("606#2B40600000000000")  # Disable Voltage
    _until(app, lambda: not mm.in_flight)
    assert c.enabled and mm.holds(m) and mm.drives()
    monkeypatch.setattr(m._sdo, "write_u16", real)
    cia.errors.clear()
    app.emergency_stop()
    _until(app, lambda: not app.stopping() and cia.errors)
    assert c.enabled and mm.holds(m)
    assert "ambiguous" in cia.errors[-1]
    app.disconnect()
    _until(app, app.worker.idle)
    assert not mm.held


def test_minimaster_holds_mit_until_the_watchdog_fd_went_out(app, monkeypatch):
    """Failed-stop (d): the watchdog cleared mit_on before its FD; while that FD fails, Mini-Master's MIT run
    still counts, so no other control path starts."""
    _recorder(app, monkeypatch)
    _connect(app)
    app.access_level = 3
    mm, m = app.minimaster, app.motor
    m.set_watchdog(1.0)
    mm.send_frame("006#FFFFFFFFFFFFFFFC")
    _until(app, lambda: not mm.in_flight and m.mit_on)
    transport = app.controller.transport
    transport.fail_send = True
    try:
        _until(app, lambda: m.watchdog_tripped)
        _pump(app, 0.3)
        assert mm.holds(m) is Holder.MIT and mm.drives()
    finally:
        transport.fail_send = False
    _until(app, lambda: not mm.drives() and not m.mit_on)


def test_minimaster_list_sync_after_a_net_io_stop_on_its_rpdo_x_node_is_refused(app, monkeypatch, tmp_path):
    """Codex 581a80a (4): 全部取消 during the DELAY; the list's SYNC would apply the buffered RPDO X = 1."""
    rec = _recorder(app, monkeypatch)
    _connect(app)
    app.access_level = 3
    win, drive, m = app.minimaster, _drive(app), app.motor
    drive.ram[(9, 1)] = FWD
    drive.ram[(1, 11)] = 2
    app.controller.nmt_start(6, confirm=True)
    m.multidrive().prepare()
    syncs = []
    monkeypatch.setattr(app.controller, "send_sync", lambda **k: syncs.append(1))
    path = tmp_path / "sync.CL"
    path.write_text(f"CMD {_multidrive_frame(6, 'NET_IO', data2=1)}\nDELAY 800\nCMD 080#\n")
    _run_list(win, path)
    _until(app, lambda: m.net_io_on and not win.in_flight)
    app.stop_net_io([m])
    _until(app, lambda: win.list_state is ListState.PAUSED and rec.errors)
    assert not syncs
    assert any("已按停止" in e for e in rec.errors)


def test_minimaster_fd_clears_a_written_net_io_x_as_a_stop(multi, monkeypatch):
    """Codex (Net IO branch): Mini-Master's FD called m.disable() only; FD does not stop a Net IO run."""
    rec = _recorder(multi, monkeypatch)
    drive = multi.controller.transport.drives[6]
    drive.ram[(9, 1)] = FWD
    multi.access_level = 3
    win, m = multi.minimaster, multi.controller.motors[6]
    win.send_frame(_net_io_x_download(6, 1))
    _until(multi, lambda: drive.od[(0x3014, 0)] == 1 and not win.in_flight)
    count = multi.net_io_stop_count(6)
    win.send_frame("006#FFFFFFFFFFFFFFFD")
    _until(multi, lambda: drive.od[(0x3014, 0)] == 0 and not multi.stopping())
    assert multi.net_io_stop_count(6) == count + 1
    assert not m.net_io_on and multi.control_holder(m) is None and not rec.errors


def test_uart_minimaster_quit_while_a_broadcast_job_waits_leaves_no_broadcast_without_free(app, monkeypatch):
    """Codex 581a80a (2): quit's FREE found no SubID (the job had not registered it yet) and the port closed
    right after the job's broadcast, so the job's own FREE failed."""
    _recorder(app, monkeypatch)
    app.settings.update(backend="mock-uart", channel="mock", nodes="6")
    _connect(app)
    app.access_level = 3
    controller = app.controller
    serial = controller.transport._port
    m = controller.motors[6]
    entered, go, written = threading.Event(), threading.Event(), threading.Event()
    real_control, real_write, real_close = m._require_control, serial.write, controller.close

    def paused():
        entered.set()
        go.wait(2.0)
        return real_control()

    def write(data):
        if serial.closed:
            raise OSError("port closed")
        count = real_write(data)
        if bytes(data).hex(" ").startswith("00 65 01 06 06"):
            written.set()
        return count

    monkeypatch.setattr(m, "_require_control", paused)
    monkeypatch.setattr(serial, "write", write)
    monkeypatch.setattr(controller, "close", lambda: written.wait(1.0) and None or real_close())
    app.minimaster.entry.set("00 65 01 06 06 00 00 00 00")  # SVON to SubID 6
    app.minimaster.send_frame()
    _until(app, entered.is_set)
    threading.Timer(0.3, go.set).start()
    app.destroy = lambda: None
    try:
        app._quit()
    finally:
        go.set()
        del app.destroy
    time.sleep(0.5)
    sent = [b.hex(" ")[:14] for b in serial.broadcasts]
    if "00 65 01 06 06" in sent:
        assert "00 65 01 06 05" in sent[sent.index("00 65 01 06 06") :]


def test_minimaster_nmt_stop_after_its_net_io_x_leaves_an_esc_that_works(multi, monkeypatch):
    """Gemini 66e5827 #1: X = 1, then NMT Stop from Mini-Master; the later Esc must not time out."""
    rec = _recorder(multi, monkeypatch)
    page, drive = _net_io(multi, {(9, 1): FWD}, x=0, shown=False)
    multi.access_level = 3
    win = multi.minimaster
    win.send_frame(_net_io_x_download(6, 1))
    _until(multi, lambda: drive.od[(0x3014, 0)] == 1 and not win.in_flight)
    win.send_frame("000#0206")
    _until(multi, lambda: not win.in_flight and not multi.worker.busy())
    assert drive.od[(0x3014, 0)] == 0
    multi.emergency_stop()
    _until(multi, lambda: not multi.stopping() and not multi.worker.busy())
    _pump(multi, 0.5)
    assert not any("切斷馬達電源" in e for e in rec.errors)


def test_minimaster_command_list_is_refused_without_a_confirm_while_a_stop_runs(multi, monkeypatch, tmp_path):
    rec = _recorder(multi, monkeypatch)
    _page, drive = _net_io(multi, {(9, 1): FWD}, x=0, shown=False)
    multi.access_level = 3
    path = tmp_path / "netio.CL"
    path.write_text(f"DELAY 300\nCMD {_net_io_x_download(6, 1)}\n")
    gate = threading.Event()
    stop = threading.Thread(target=gate.wait, args=(5.0,), daemon=True)
    stop.start()
    multi.stop_threads = (*multi.stop_threads, stop)
    try:
        _run_list(multi.minimaster, path)
    finally:
        gate.set()
        stop.join(5.0)
    _pump(multi, 0.5)
    assert not rec.asked and "已按停止" in rec.errors.pop()
    assert multi.minimaster.list_state is ListState.LOADED and drive.od[(0x3014, 0)] == 0
