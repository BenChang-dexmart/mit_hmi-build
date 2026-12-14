# ruff: noqa: F811  (fixtures from test_hmi are also test arguments)

import threading
import time
from types import SimpleNamespace

import pytest
from test_hmi import (  # noqa: F401
    FAST_SLOPE,
    FWD,
    _connect,
    _copy_dialog,
    _diag_refresh,
    _drive,
    _drive_of,
    _enable,
    _enable_mode,
    _jg_sent,
    _md_two_axes,
    _multidrive_frame,
    _net_io_x_download,
    _observe_download,
    _page,
    _press,
    _pump,
    _quiet,
    _ready,
    _recorder,
    _run_list,
    _set,
    _torque_guard,
    _until,
    app,
    cia,
    multi,
)

from dexmart.cia402 import decode_state
from dexmart.errors import (
    SafetyError,
    SdoTimeoutError,
    StaleStateError,
    TransportError,
)
from dexmart.motor import NET_IO_X
from dexmart_hmi import worker
from dexmart_hmi.minimaster import Holder, ListState


def test_a_keypad_refusal_while_mit_streams_goes_to_the_status_bar(multi, monkeypatch):
    from dexmart_hmi.pages import CalcDialog

    boxes = []
    for kind in ("showwarning", "showinfo", "showerror"):
        monkeypatch.setattr(f"tkinter.messagebox.{kind}", lambda *a, kind=kind, **k: boxes.append(kind))
    multi.select_axis(6)
    node6 = multi.motor
    keypad = CalcDialog(multi, "03-03", {"eep": 0, "ram": 0})
    multi.select_axis(7)
    _pump(multi, 0.3)
    monkeypatch.setattr(multi, "mit_active", lambda: True)
    notes = []
    monkeypatch.setattr(multi, "note", lambda text, *a: notes.append(text))
    before = _drive_of(multi, 6).ram.get((3, 3))
    keypad.target.set("ram")
    keypad.display.set("1234")
    keypad._ok()
    _pump(multi, 0.5)
    assert not boxes and any("Node 6" in n and "03-03" in n for n in notes)
    assert _drive_of(multi, 6).ram.get((3, 3)) == before and node6 is not multi.motor


def test_diagnosis_refusals_while_mit_streams_go_to_the_status_bar(app, monkeypatch):
    boxes = []
    for kind in ("showwarning", "showinfo", "showerror"):
        monkeypatch.setattr(f"tkinter.messagebox.{kind}", lambda *a, kind=kind, **k: boxes.append(kind))
    _connect(app)
    _drive(app).ram[(1, 11)], _drive(app).ram[(1, 12)] = 0, 7
    diag = _diag_refresh(app, lambda rows: "Diag10" in rows and rows["Diag10"].resolved is None)
    monkeypatch.setattr(app, "mit_active", lambda: True)
    notes = []
    monkeypatch.setattr(app, "note", lambda text, *a: notes.append(text))
    for key, words in (("Diag10", "03-xx"), ("Diag03", "量測值")):
        diag.tree.selection_set(key)
        diag._edit(None)
        assert not boxes and words in notes[-1]


def test_diagnosis_parameter_rows_open_no_keypad_while_mit_streams(app, monkeypatch):
    from dexmart_hmi.pages import CalcDialog

    boxes = []
    for kind in ("showwarning", "showinfo", "showerror"):
        monkeypatch.setattr(f"tkinter.messagebox.{kind}", lambda *a, kind=kind, **k: boxes.append(kind))
    _connect(app)
    drive = _drive(app)
    drive.ram[(1, 11)], drive.ram[(1, 12)], drive.od[(0x3046, 3)] = 0, 1, 2
    diag = _diag_refresh(app, lambda rows: rows["Diag10"].resolved == "參數 03-03")
    monkeypatch.setattr(app, "mit_active", lambda: True)
    monkeypatch.setattr(app, "locked", lambda entry: True)  # an engineer-level parameter: no level box either
    notes = []
    monkeypatch.setattr(app, "note", lambda text, *a: notes.append(text))
    diag.tree.selection_set("Diag10")
    diag._edit(None)
    _pump(app, 0.2)
    assert not boxes and not [w for w in app.winfo_children() if isinstance(w, CalcDialog)]
    assert "MIT" in notes[-1]


def test_copy_params_reports_a_failed_backup_and_writes_nothing(multi, monkeypatch, tmp_path):
    from dexmart_hmi import copy_params

    blocked = tmp_path / "file"
    blocked.write_text("x")
    monkeypatch.setattr(copy_params, "backup_dir", lambda: blocked)  # mkdir fails: a file is in the way
    target = multi.controller.motors[7]
    rep = copy_params.copy_to({"01-04": 3500}, target, "t")
    assert "備份失敗" in rep.error and rep.written == 0 and _drive_of(multi, 7).eep[(1, 4)] != 3500
    assert not rep.read_back and not rep.backup


@pytest.mark.parametrize("change", ["reconnect", "driver file"])
def test_copy_params_dialog_refuses_after_the_source_changed(multi, monkeypatch, change):
    dialog = _copy_dialog(multi)
    _press(dialog.targets, "7")
    if change == "reconnect":
        multi.disconnect()
        _pump(multi, 0.5)
    else:  # 進階設定 → 驅動器型號, or a language change: the menus name rows of the old file
        multi.motor.use_driver_file(("OMS2", "MD1", 101))
    warned = []
    monkeypatch.setattr("tkinter.messagebox.showwarning", lambda t, text, **k: warned.append(text))
    dialog.compare_btn.invoke()
    assert warned and not dialog.winfo_exists()


def test_offline_file_window_names_its_file_and_disables_drive_buttons_until_connected(app):
    from pathlib import Path

    from dexmart.snapshot import load_pelb
    from dexmart_hmi.pages import FileWindow

    params = app.pages["params"]
    win = FileWindow(
        app,
        str(Path(__file__).parent / "data" / "106.PELB"),
        load_pelb(Path(__file__).parent / "data" / "106.PELB"),
    )
    _pump(app, 0.1)
    assert params.offline_box.get() in win.title()
    assert all(b.instate(["disabled"]) for b in win.drive_buttons)
    _connect(app)
    _until(app, lambda: all(not b.instate(["disabled"]) for b in win.drive_buttons), 3.0)
    win.destroy()


def test_connecting_from_another_offline_file_says_which_file_is_used(app):
    params = app.pages["params"]
    other = next(label for label in params.offline_box.cget("values") if not label.startswith("OMS2"))
    params.offline_box.set(other)
    params._offline_picked()
    _connect(app)
    assert other in app.status_label.cget("text") and "OMS2MD1 V0100" in app.status_label.cget("text")


def test_multidrive_rows_follow_the_a_hmi_notes():
    from dexmart_hmi.multidrive_window import parse_row, position_value

    assert parse_row(1, "6", "JG", True, "0", "-50", False).data2 == -50
    row = parse_row(1, "6", "CMA", False, "1", "-1", False)
    assert position_value(row) == 0x1FFFF and not row.echo
    assert parse_row(1, "6", "NET_IO", True, "0", "65535", False).data2 == 65535
    for args in [
        ("", "ISTOP", True, "0", "0", False),  # no SubID
        ("6", "ISTOP", True, "0", "5", False),  # stops need Data 0
        ("6", "JG", True, "3", "50", False),  # JG: Data1 0
        ("6", "CMA", True, "0", "1", True),  # not a Lite command
        ("6", "SO", False, "0", "0", False),  # NoEcho SO does not fit the 8-bit CMD
        ("6", "JG", True, "0", "40000", False),
    ]:
        with pytest.raises(ValueError):
            parse_row(1, *args)


def test_multidrive_window_sends_confirms_and_frees_on_close(app, monkeypatch, caplog):
    caplog.set_level("INFO", logger="dexmart_hmi")
    confirms, errors = [], []
    monkeypatch.setattr(app, "confirm", lambda *a, **k: confirms.append(a[1]) or True)
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda *a, **k: errors.append(a[1]))
    _connect(app)
    drive = _drive(app)
    drive.ram[(1, 11)] = 2  # position mode: Multi-Drive mapping (§16)
    app.controller.nmt_start(6, confirm=True)  # the mock powers on pre-operational; the bench drive does not
    win = app.md_window
    win.show()
    page = win.page
    labels = dict(page.commands)
    assert page.rows[0]["node"].get() == "6"
    page.rows[0]["cmd"].set(labels["NULL"])
    page.send_commands()
    _until(app, lambda: "Node 6" in page.received.get("1.0", "end"))
    assert confirms == []  # NULL cannot move the motor
    page.rows[0]["cmd"].set(labels["JG"])
    page.rows[0]["d2"].set("50")
    page.send_commands()
    assert (
        errors and "JG" in errors[-1] and drive.rpdo_log[-1][1][(0x3051, 1)] == 99
    )  # no speed limit: refused
    page.limit.set("40")
    page.send_commands()
    assert "超過速度上限" in errors[-1]
    page.limit.set("100")
    page.send_commands()
    _until(app, lambda: drive.rpdo_log[-1][1][(0x3051, 1)] == 10)
    assert "Node 6：JG" in confirms[-1]
    _until(app, lambda: not page._busy)
    win._close()  # closing sends FREE to drives that got a motion command
    assert drive.rpdo_log[-1][1][(0x3051, 1)] == 5 and win.state() == "withdrawn"
    text = "\n".join(
        r.getMessage() for r in caplog.records
    )  # the bench record: sends, refusals, the close stop
    assert "Multi-Drive sent: Node 6  JG" in text and "refused" in text and "close: FREE to node 6" in text


def test_multidrive_lite_window_offers_only_lite_commands_and_istop_all(app, monkeypatch):
    monkeypatch.setattr(app, "confirm", lambda *a, **k: True)
    _connect(app)
    drive = _drive(app)
    drive.ram[(1, 11)] = 2
    app.controller.nmt_start(6, confirm=True)
    page = app.md_lite_window.page
    assert [n for n, _l in page.commands] == [
        "ISTOP",
        "FREE",
        "SVON",
        "SVOFF",
        "ALM_RST",
        "BRAKE",
        "JG",
        "NET_IO",
        "NULL",
    ]
    page.rows[0]["cmd"].set(dict(page.commands)["SVON"])
    page.send_commands()
    _until(app, lambda: drive.rpdo_log and drive.rpdo_log[-1] == (4, {(0x305B, 1): 6, (0x305B, 2): 0}))
    _until(app, lambda: not page._busy)
    page.stop_all()
    _until(app, lambda: drive.rpdo_log[-1] == (4, {(0x305B, 1): 0, (0x305B, 2): 0}))
    assert "Node 6  ISTOP" in page.sent.get("1.0", "end")


def test_multidrive_net_io_row_is_not_sent_once_a_stop_began_at_its_net_io_check(app, monkeypatch):
    _quiet(monkeypatch, app)
    _connect(app)
    drive = _drive(app)
    drive.ram[(1, 11)] = 2
    app.controller.nmt_start(6, confirm=True)
    motor = app.motor
    real = motor._require_net_io

    def stop_lands(*args):
        app.stop_gen += 1
        return real(*args)

    monkeypatch.setattr(motor, "_require_net_io", stop_lands)
    page = app.md_window.page
    page.rows[0]["cmd"].set(dict(page.commands)["NET_IO"])
    page.rows[0]["d2"].set("1")
    page.send_commands()
    _until(app, lambda: not page._busy)
    assert [v for _n, v in drive.rpdo_log if v.get((0x3051, 1)) == 0x14] == []
    assert not motor._net_io_written


def test_multidrive_net_io_row_is_refused_while_the_emergency_stop_still_runs(app, monkeypatch):
    _quiet(monkeypatch, app)
    _connect(app)
    drive = _drive(app)
    drive.ram[(1, 11)] = 2
    app.controller.nmt_start(6, confirm=True)
    gate, run_stops = threading.Event(), app.controller.run_stops

    def slow_stops(motors):
        gate.wait(3.0)
        return run_stops(motors)

    monkeypatch.setattr(app.controller, "run_stops", slow_stops)
    confirms = []

    def esc_in_the_box(*a, **k):
        confirms.append(a[1])
        if len(confirms) == 1:
            app.emergency_stop()
        return True

    monkeypatch.setattr(app, "confirm", esc_in_the_box)
    page = app.md_window.page
    page.rows[0]["cmd"].set(dict(page.commands)["NET_IO"])
    page.rows[0]["d2"].set("1")
    try:
        page.send_commands()
        _until(app, lambda: not page._busy)
        page.send_commands()
        assert len(confirms) == 1 and not page._busy
    finally:
        gate.set()
    _until(app, lambda: not app.stopping())
    assert [v for _n, v in drive.rpdo_log if v.get((0x3051, 1)) == 0x14] == []
    assert not app.motor._net_io_written


@pytest.mark.parametrize("during", ["emergency stop", "disconnect"])
def test_multidrive_net_io_row_confirmed_after_a_stop_in_the_box_is_not_sent(app, monkeypatch, during):
    _quiet(monkeypatch, app)
    errors = []
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda *a, **k: errors.append(a))
    _connect(app)
    drive = _drive(app)
    drive.ram[(1, 11)] = 2
    app.controller.nmt_start(6, confirm=True)

    def stop_in_the_box(*a, **k):
        if during == "disconnect":
            app.disconnect()
        else:
            app.emergency_stop()
            for thread in app.stop_threads:
                thread.join(5)
        return True

    monkeypatch.setattr(app, "confirm", stop_in_the_box)
    page = app.md_window.page
    page.rows[0]["cmd"].set(dict(page.commands)["NET_IO"])
    page.rows[0]["d2"].set("1")
    page.send_commands()
    _until(app, lambda: not page._busy and not app.stopping())
    app.update()
    assert [v for _n, v in drive.rpdo_log if v.get((0x3051, 1)) == 0x14] == []
    assert errors == []


def test_minimaster_parses_cansend_and_sends_only_safe_frames(app):
    from dexmart.frame import Frame
    from dexmart_hmi.capture_log import candump_line
    from dexmart_hmi.minimaster import RunKind, parse_cansend, plan

    assert parse_cansend(" 603#40.00.10.00.00.00.00.00 ") == Frame(0x603, bytes.fromhex("4000100000000000"))
    for bad in ("603", "800#00", "603#123", "603#00112233445566778899", "R603#"):
        with pytest.raises(ValueError):
            parse_cansend(bad)
    assert candump_line(1.5, Frame(0x6, b"\xff" * 7 + b"\xfd")) == "(1.500000) can0 006#FFFFFFFFFFFFFFFD"
    _connect(app)
    c = app.controller
    read = plan(c, parse_cansend("606#4001100000000000"))  # 1001h error register
    assert read.kind == "read" and read.call()[0] & 0xE0 == 0x40
    assert plan(c, parse_cansend("006#FFFFFFFFFFFFFFFD")).kind == "stop"
    refused = [
        "606#2B11030406000000",  # SDO download (RAM 01-11 = 6)
        "000#0106",  # NMT start
        "006#FFFFFFFFFFFFFFFC",  # MIT enter motor mode (FC)
        "007#FFFFFFFFFFFFFFFD",  # FD to a node that is not connected
        "206#0500000000",  # FREE to RPDO1 before Multi-Drive prepare(): mapping not known
        "206#0A00003200",  # JG
    ]
    for text in refused:
        with pytest.raises(ValueError):
            plan(c, parse_cansend(text))
    drive = _drive(app)
    drive.ram[(1, 11)] = 2
    c.nmt_start(6, confirm=True)
    app.motor.multidrive().prepare()
    for text in ("206#0500000000", "206#6900000000"):  # FREE with and without echo
        free = plan(c, parse_cansend(text))
        assert free.kind == "stop" and free.release is RunKind.MULTI_DRIVE
    with pytest.raises(ValueError):
        plan(c, parse_cansend("206#0600000000"))  # SVON


def test_minimaster_runs_a_command_list_and_refuses_one_with_an_unsafe_frame(app, monkeypatch, tmp_path):
    """A_HMI's .CL file (CMD / DELAY). A_HMI sends any frame; here the whole file passes the send rules first."""
    from dexmart_hmi.minimaster import parse_command_list

    assert parse_command_list("CMD 11 03 00 0F 00 01\n\nDELAY 20\n") == [
        (1, "CMD", "11 03 00 0F 00 01"),
        (3, "DELAY", 20),
    ]
    for bad in ("DELAY 20", "CMD 606#40\nDELAY 0", "CMD 606#40\nWAIT 5", "CMD", "CMD 606#40\nDELAY 1 2"):
        with pytest.raises(ValueError):
            parse_command_list(bad)
    rec = _recorder(app, monkeypatch)
    _connect(app)
    window, drive = app.minimaster, _drive(app)
    words = len(drive.controlwords)
    bad = tmp_path / "bad.CL"
    bad.write_text("CMD 606#4001100000000000\nDELAY 5\nCMD 606#2B40600006000000\n")  # line 3: 6040h download
    reads = []
    real = window.send_frame
    monkeypatch.setattr(
        window,
        "send_frame",
        lambda text=None, then=None, *since: (reads.append(text), real(text, then, *since)),
    )
    _run_list(window, bad)
    assert "3" in rec.errors.pop() and not reads and window.list_state is ListState.LOADED  # not even line 1
    good = tmp_path / "good.CL"
    good.write_text("CMD 606#4001100000000000\nDELAY 5\nCMD 606#4041600000000000\n")
    _run_list(window, good)
    assert window.start_button.instate(["disabled"]) and window.stop_button.instate(["!disabled"])
    _until(app, lambda: window.list_state is ListState.LOADED)
    assert reads == ["606#4001100000000000", "606#4041600000000000"] and not rec.errors
    window.cycle.set(True)  # again from the top until stopped
    window.start_list()
    _until(app, lambda: len(reads) >= 6)
    window.stop_list()
    count = len(reads)
    for _ in range(20):
        app.update()
        time.sleep(0.005)
    assert len(reads) <= count and window.list_state is ListState.PAUSED
    assert window.start_button.instate(["!disabled"])
    window.cycle.set(False)
    timeout = tmp_path / "timeout.CL"
    timeout.write_text("CMD 607#4001100000000000\nCMD 606#4001100000000000\n")  # node 7 is not on the bus
    _run_list(window, timeout)
    _until(app, lambda: window.list_state is ListState.PAUSED, 15.0)
    _pump(app, 0.05)
    assert "第 1 行" in rec.errors.pop() and reads[-1].startswith("607#") and len(drive.controlwords) == words
    stops = tmp_path / "stops.CL"
    stops.write_text("CMD 006#FFFFFFFFFFFFFFFD\nDELAY 1\nCMD 606#4001100000000000\n")  # FD, then a read
    _run_list(window, stops)
    _until(app, lambda: window.list_state is ListState.LOADED)
    assert reads[-2:] == ["006#FFFFFFFFFFFFFFFD", "606#4001100000000000"] and not rec.errors

    def dead():
        raise OSError("No buffer space available")

    monkeypatch.setattr(app.motor, "disable", dead)  # a stop that cannot go out pauses the list, with one box
    window.start_list()
    _until(app, lambda: window.list_state is ListState.PAUSED and rec.errors)
    assert (
        "第 1 行" in rec.errors[-1]
        and reads[-1].startswith("006#")
        and window.start_button.instate(["!disabled"])
    )


def test_minimaster_window_captures_both_directions_and_stops_listening_when_closed(
    app, monkeypatch, tmp_path
):
    _connect(app)
    win = app.minimaster
    win.show()
    session = app.controller.session
    assert session.tap == win.log.on_frame
    win.entry.set("606#4001100000000000")
    win.send_frame()
    _until(app, lambda: "回覆" in win.status.cget("text"))
    _until(
        app, lambda: "606#40 01 10 00" in win.text.get("1.0", "end") and "586#" in win.text.get("1.0", "end")
    )
    dump = win.log.candump_text()
    assert "can0 606#4001100000000000" in dump and " can0 586#" in dump
    win.entry.set("606#2B11030406000000")
    errors = []
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda *a, **k: errors.append(a[1]))
    win.send_frame()
    assert errors and "不送出" in errors[0]
    path = app.export_diagnostics(tmp_path / "diag.zip")
    import zipfile

    assert "candump.log" in zipfile.ZipFile(path).namelist()
    win._close()
    assert session.tap is None


def test_language_change_keeps_the_minimaster_capture(app):
    _connect(app)
    win = app.minimaster
    win.show()
    win.entry.set("606#4001100000000000")
    win.send_frame()
    _until(app, lambda: " can0 586#" in win.log.candump_text())
    before = win.log.candump_text()
    app.set_language("en")
    _pump(app, 2.0)
    assert app.minimaster is not win and app.minimaster.log.candump_text().startswith(before)
    app.set_language("zh_TW")


def test_session_tap_sees_rx_and_tx_and_a_failing_tap_is_harmless():
    from dexmart.frame import Frame
    from dexmart.session import Session
    from dexmart.transport.mock import MockDrive, MockTransport

    session = Session(MockTransport([MockDrive(6)]), sdo_timeout=0.5)
    try:
        seen = []
        session.tap = lambda d, f: seen.append((d, f.can_id))
        session.sdo_exchange(6, bytes.fromhex("4001100000000000"))
        assert ("tx", 0x606) in seen and ("rx", 0x586) in seen

        def boom(d, f):
            raise RuntimeError("tap")

        session.tap = boom
        assert session.sdo_exchange(6, bytes.fromhex("4001100000000000"))[0] & 0xE0 == 0x40
        session.send(Frame(0x7FF, b""))
    finally:
        session.close()


def test_minimaster_motion_frames_need_level_3_and_a_confirm(app, monkeypatch):
    """Level 3 sends frames that can make a motor run, through the SDK call that sends the same frame; level 0
    refuses them."""
    from dexmart import mit
    from dexmart_hmi.minimaster import RunKind

    rec = _recorder(app, monkeypatch)
    _connect(app)
    win, drive = app.minimaster, _drive(app)
    win.send_frame("006#FFFFFFFFFFFFFFFC")
    assert "存取等級 3" in rec.errors.pop() and mit.ENTER_MOTOR_MODE not in drive.mit_frames
    app.access_level = 3
    rec.answer = False
    win.send_frame("006#FFFFFFFFFFFFFFFC")
    _pump(app, 0.2)
    assert len(rec.asked) == 1 and "MIT FC（Node 6）" in rec.asked[0] and not rec.errors
    assert mit.ENTER_MOTOR_MODE not in drive.mit_frames
    rec.answer = True
    win.send_frame("006#FFFFFFFFFFFFFFFC")
    _until(app, lambda: mit.ENTER_MOTOR_MODE in drive.mit_frames and not win.in_flight)
    assert app.motor.enable_attempted and app.motor.limits is not None
    assert win.held == {(6, RunKind.MIT)}
    for text in (
        "007#FFFFFFFFFFFFFFFC",  # node 7 is not connected: no stop could reach it
        "186#0000",  # a TPDO id: a reply, not a command
        "606#2B40600099990000",  # 6040h word with no CiA 402 method
        "606#2311030406000000",  # a parameter as 32 bits
        "606#2108100000000000",  # segmented download
        "206#0600000000",  # RPDO1 while Multi-Drive is not prepared
    ):
        asked = len(rec.asked)
        win.send_frame(text)
        assert rec.errors.pop() and len(rec.asked) == asked, text
    app.emergency_stop()
    assert drive.mit_frames[-1] == mit.EXIT_MOTOR_MODE and not win.held


def test_minimaster_net_io_x_is_not_sent_while_the_emergency_stop_still_runs(app, monkeypatch):
    _recorder(app, monkeypatch)
    _connect(app)
    app.access_level = 3
    win, drive, m = app.minimaster, _drive(app), app.motor
    drive.ram[(9, 1)] = 1  # X0 = FWD
    gate, run_stops = threading.Event(), app.controller.run_stops

    def slow_stops(motors):
        gate.wait(3.0)
        return run_stops(motors)

    monkeypatch.setattr(app.controller, "run_stops", slow_stops)
    app.emergency_stop()
    try:
        win.send_frame("606#2B14300001000000")
        _until(app, lambda: not win.in_flight)
        assert drive.od[(0x3014, 0)] == 0 and not m.net_io_on
    finally:
        gate.set()
    _until(app, lambda: not app.stopping())


@pytest.mark.parametrize("frame", ["606#2B14300001000000", "206#1400000100"])
def test_minimaster_net_io_x_is_not_sent_once_a_stop_began_at_its_09_16_read(app, monkeypatch, frame):
    rec = _recorder(app, monkeypatch)
    _connect(app)
    app.access_level = 3
    win, drive, m = app.minimaster, _drive(app), app.motor
    drive.ram[(9, 1)] = FWD
    drive.ram[(1, 11)] = 2
    app.controller.nmt_start(6, confirm=True)
    m.multidrive().prepare()
    real = m._require_net_io

    def stop_lands(*args):
        app.stop_gen += 1
        return real(*args)

    monkeypatch.setattr(m, "_require_net_io", stop_lands)
    win.send_frame(frame)
    _until(app, lambda: rec.errors and not win.in_flight)
    assert "已按停止" in rec.errors.pop()
    assert drive.od[(0x3014, 0)] == 0 and not m.net_io_on
    assert [v for _n, v in drive.rpdo_log if v.get((0x3051, 1)) == 0x14] == []


def test_minimaster_level3_writes_go_through_the_sdk_and_esc_stops_them(app, monkeypatch):
    rec = _recorder(app, monkeypatch)
    _connect(app)
    app.access_level = 3
    win, drive, m = app.minimaster, _drive(app), app.motor
    drive.ram[(9, 1)] = 1  # X0 = FWD
    win.send_frame("606#2B14300001000000")  # Net IO X = 1 through write_net_io
    _until(app, lambda: drive.od[(0x3014, 0)] == 1)
    assert m.net_io_on and "Node 6" in rec.asked[-1]
    app.emergency_stop()
    _until(app, lambda: drive.od[(0x3014, 0)] == 0 and not app.stopping())  # run_stops' X = 0, then it ends
    drive.ram[(1, 11)] = 5
    drive.ram[(5, 23)] = 500
    words = len(drive.controlwords)
    win.send_frame("606#2B40600006000000")  # 6040h = 06h: Shutdown
    _until(app, lambda: len(drive.controlwords) > words)
    win.send_frame("606#2B40600007000000")  # Switch On: cia402().prepare(), then the SDK's switch_on()
    _until(app, lambda: m.cia402().enabled)
    asked, words = len(rec.asked), len(drive.controlwords)
    win.send_frame("606#2B40600006000000")  # the CiA 402 state this window set does not refuse it
    _until(app, lambda: len(drive.controlwords) > words)
    assert len(rec.asked) > asked and not rec.errors
    words = len(drive.controlwords)
    win.send_frame("606#2B40600007000000")
    _until(app, lambda: len(drive.controlwords) > words and m.cia402().enabled)
    app.emergency_stop()
    _until(app, lambda: not m.cia402().enabled)
    assert drive.controlwords[-1] == 0x00  # Disable Voltage from the registered CiA 402 stop


def test_minimaster_stop_during_a_motion_send_is_sent_again_after_it(app, monkeypatch):
    rec = _recorder(app, monkeypatch)
    _connect(app)
    app.access_level = 3
    win, drive, m = app.minimaster, _drive(app), app.motor
    drive.ram[(9, 1)] = 1  # X0 = FWD

    seen = []

    def raced(request):
        if (request.index, request.value) == (0x3014, 1):
            app.stop_gen += 1
            seen.append(drive.od[(0x3014, 0)])

    _observe_download(m, monkeypatch, after=raced)
    assert not app._controlled()
    win.send_frame("606#2B14300001000000")
    _until(app, lambda: seen and not m._net_io_written)
    assert seen == [1] and drive.od[(0x3014, 0)] == 0 and not rec.errors


@pytest.mark.parametrize("stage", ["before", "after"])
def test_minimaster_stop_landing_while_switch_on_goes_out_ends_with_disable_voltage(app, monkeypatch, stage):
    from dexmart import cia402

    rec = _recorder(app, monkeypatch)
    _connect(app)
    app.access_level = 3
    win, drive, m = app.minimaster, _drive(app), app.motor
    drive.ram[(1, 11)] = 5
    fired = []

    def download(request):
        if request.index == 0x6040 and request.value == cia402.SWITCH_ON and not fired:
            fired.append(1)
            app.stop_gen += 1
            app.controller.run_stops([m])

    _observe_download(m, monkeypatch, **{stage: download})
    win.send_frame("606#2B40600007000000")
    _until(app, lambda: fired and not win.in_flight and not m.cia402().enabled)
    assert drive.controlwords[-1] == cia402.DISABLE_VOLTAGE
    if stage == "before":
        assert cia402.SWITCH_ON not in drive.controlwords
        assert len(rec.errors) == 1 and "已按停止" in rec.errors[0]
    else:
        assert drive.controlwords.count(cia402.SWITCH_ON) == 1 and not rec.errors


@pytest.mark.parametrize("event", ["logout", "stop"])
def test_minimaster_enable_operation_sends_no_enable_word_after_a_logout_or_stop_during_the_walk(
    app, monkeypatch, event
):
    """Codex 581a80a (1): the level or a stop changes while enable_operation waits for switched_on."""
    from dexmart import cia402

    _recorder(app, monkeypatch)
    _connect(app)
    app.access_level = 3
    win, drive, m = app.minimaster, _drive(app), app.motor
    drive.ram[(1, 11)] = 5

    def download(request):
        if request.index == 0x6040 and request.value == cia402.SWITCH_ON:
            if event == "logout":
                app._access_level = 0
            else:
                app.stop_gen += 1

    _observe_download(m, monkeypatch, after=download)
    win.send_frame("606#2B4060000F000000")
    _until(app, lambda: not win.in_flight and not app.worker.busy())
    assert cia402.SWITCH_ON in drive.controlwords
    assert cia402.ENABLE_OPERATION not in drive.controlwords


@pytest.mark.parametrize("frame", ["006#FFFFFFFFFFFFFFFC", "606#2B40600007000000", "606#2B4060000F000000"])
def test_minimaster_stop_during_prepare_sends_no_enable(app, monkeypatch, frame):
    from dexmart import cia402, mit

    rec = _recorder(app, monkeypatch)
    _connect(app)
    app.access_level = 3
    win, drive, m = app.minimaster, _drive(app), app.motor
    mit_frame = frame.startswith("006")
    drive.ram[(1, 11)] = 6 if mit_frame else 5
    obj = m if mit_frame else m.cia402()
    real = obj.prepare

    def prepare():
        result = real()
        app.stop_gen += 1
        return result

    monkeypatch.setattr(obj, "prepare", prepare)
    words = list(drive.controlwords)
    win.send_frame(frame)
    _until(app, lambda: rec.errors and not win.in_flight)
    assert "已按停止" in rec.errors.pop()
    assert mit.ENTER_MOTOR_MODE not in drive.mit_frames and not m.mit_on
    assert drive.controlwords == words and not m.cia402().enabled and not win.held
    assert cia402.SWITCH_ON not in drive.controlwords


def test_minimaster_level3_multidrive_frame_uses_the_sdk_limit_and_free_on_esc(app, monkeypatch):
    rec = _recorder(app, monkeypatch)
    _connect(app)
    app.access_level = 3
    win, drive, m = app.minimaster, _drive(app), app.motor
    drive.ram[(1, 11)] = 2
    app.controller.nmt_start(6, confirm=True)
    md = m.multidrive()
    md.prepare()
    win.send_frame("206#0A00003200")  # JG 50: no speed limit set yet
    _until(app, lambda: rec.errors)
    assert "set_speed_limit" in rec.errors.pop()
    md.set_speed_limit(100)
    win.send_frame("206#0A00003200")
    _until(app, lambda: drive.rpdo_log and drive.rpdo_log[-1][1].get((0x3051, 1)) == 10)
    assert drive.rpdo_log[-1][1][(0x3051, 3)] == 50 and md.motion_sent
    win.send_frame("206#0A01003200")  # DATA1 must be 0 for JG: the SDK would send another frame
    assert "DATA" in rec.errors.pop()
    app.emergency_stop()
    _until(app, lambda: drive.rpdo_log[-1][1].get((0x3051, 1)) == 5)  # FREE from Controller.run_stops


def test_minimaster_motion_is_refused_while_mit_streams(app, monkeypatch):
    rec = _recorder(app, monkeypatch)
    _connect(app)
    app.access_level = 3
    win = app.minimaster
    monkeypatch.setattr(app, "mit_active", lambda: True)
    notes = []
    monkeypatch.setattr(app, "note", lambda text, *a, **k: notes.append(text))
    win.send_frame("006#FFFFFFFFFFFFFFFC")
    assert notes and "MIT" in notes[-1] and not rec.asked and not rec.errors


def test_minimaster_keeps_its_own_cia402_run_with_the_cia402_window_open(app, monkeypatch):
    from dexmart import cia402

    rec = _recorder(app, monkeypatch)
    drive = _ready(rec)
    app.access_level = 3
    win, m = app.minimaster, app.motor
    assert app.cia402.state() != "withdrawn"
    win.send_frame("606#2B40600006000000")
    _until(app, lambda: drive.controlwords and not win.in_flight)
    win.send_frame("606#2B40600007000000")
    _until(
        app, lambda: m.cia402().enabled and drive.controlwords[-1] == cia402.SWITCH_ON and not win.in_flight
    )
    assert app.control_holder(m) is Holder.MINI_MASTER
    win.send_frame("606#2B40600000000000")
    _until(app, lambda: not m.cia402().enabled and not win.in_flight)
    assert drive.controlwords[-1] == cia402.DISABLE_VOLTAGE and not rec.errors
    words = len(drive.controlwords)
    win.send_frame("606#2B40600006000000")
    _until(app, lambda: len(drive.controlwords) > words and not win.in_flight)
    win.send_frame("606#2B40600007000000")
    _until(app, lambda: m.cia402().enabled and not win.in_flight)
    _page(app).do_disable_voltage()
    _until(app, lambda: not m.cia402().enabled and not _page(app)._busy)
    _enable(rec)
    assert app.control_holder(m) is Holder.CIA402
    app.emergency_stop()


def test_cia402_window_enable_sends_nothing_after_a_stop_during_its_confirm(app, monkeypatch):
    rec = _recorder(app, monkeypatch)
    drive = _ready(rec)

    def confirm(title, text, motor=None, **k):
        rec.asked.append(text)
        app.emergency_stop()
        return True

    monkeypatch.setattr(app, "confirm", confirm)
    words = len(drive.controlwords)
    _page(app).do_enable()
    _pump(app, 0.2)
    assert rec.asked and not _page(app)._busy and len(drive.controlwords) == words
    assert not app.motor.cia402().enabled


def test_minimaster_ram_09_16_after_its_net_io_x_is_written_and_esc_says_x_is_not_cleared(app, monkeypatch):
    """User 2026-12-10: access level 3 writes 09-16 while X is on. The stop is as it was: under inverted logic
    it leaves X alone and asks for the power to be cut."""
    rec = _recorder(app, monkeypatch)
    _connect(app)
    app.access_level = 3
    win, m, drive = app.minimaster, app.motor, _drive(app)
    from dexmart.params import ParamId

    ram_09_16 = ParamId.parse("09-16").address("ram")
    set_net_io_x = f"606#2B{NET_IO_X & 0xFF:02X}{NET_IO_X >> 8:02X}0002000000"
    set_ram_09_16 = f"606#2B{ram_09_16[0] & 0xFF:02X}{ram_09_16[0] >> 8:02X}{ram_09_16[1]:02X}01000000"
    win.send_frame(set_net_io_x)
    _until(app, lambda: drive.od.get((NET_IO_X, 0)) == 2 and not win.in_flight)
    win.send_frame(set_ram_09_16)
    _until(app, lambda: drive.ram[(9, 16)] == 1 and not win.in_flight)
    assert m.net_io_on and not rec.errors
    app.emergency_stop()
    _until(app, lambda: not app.stopping() and any("切斷馬達電源" in e for e in rec.errors))
    assert drive.od[(0x3014, 0)] == 2


def test_minimaster_mit_frame_that_reencodes_differently_is_refused(app, monkeypatch):
    from dexmart import mit

    rec = _recorder(app, monkeypatch)
    _connect(app)
    app.access_level = 3
    app.motor.set_watchdog(1.0)
    drive, win = _drive(app), app.minimaster
    win.send_frame("006#FFFFFFFFFFFFFFFC")
    _until(app, lambda: mit.ENTER_MOTOR_MODE in drive.mit_frames)
    limits = app.motor.limits
    for data in (bytes.fromhex("7FFF7FF000000800"), bytes.fromhex("123456789ABCDEF0")):
        same = mit.encode_command(*mit.decode_command(data, limits), limits) == data
        sent = len(drive.mit_frames)
        win.send_frame(f"006#{data.hex().upper()}")
        _until(app, lambda: len(drive.mit_frames) > sent or rec.errors)
        assert (drive.mit_frames[-1] == data) if same else ("重新編碼" in rec.errors.pop())
    app.emergency_stop()


def test_minimaster_motion_command_list_confirms_once_and_ends_on_esc(app, monkeypatch, tmp_path):
    from dexmart import mit

    rec = _recorder(app, monkeypatch)
    _connect(app)
    win, drive = app.minimaster, _drive(app)
    app.motor.set_watchdog(1.0)
    path = tmp_path / "mit.CL"
    path.write_text("CMD 006#FFFFFFFFFFFFFFFC\nDELAY 30\nCMD 006#7FFF7FF000000800\nDELAY 30\n")
    _run_list(win, path)
    assert "存取等級 3" in rec.errors.pop() and win.list_state is ListState.LOADED
    app.access_level = 3
    win.cycle.set(True)
    win.start_list()
    assert len(rec.asked) == 1 and "MIT FC" in rec.asked[0] and "控制幀" in rec.asked[0]
    _until(app, lambda: drive.mit_frames.count(mit.ENTER_MOTOR_MODE) >= 2)
    assert len(rec.asked) == 1
    app.emergency_stop()
    assert win.list_state is ListState.LOADED and win.at == 0
    sent = len(drive.mit_frames)
    _pump(app, 0.3)
    assert len(drive.mit_frames) == sent and drive.mit_frames[-1] == mit.EXIT_MOTOR_MODE


def test_uart_minimaster_level3_multidrive_broadcast_and_free_on_esc(app, monkeypatch):
    rec = _recorder(app, monkeypatch)
    app.settings.update(backend="mock-uart", channel="mock", nodes="6")
    _connect(app)
    serial = app.controller.transport._port
    mm = app.minimaster
    mm.entry.set("00 65 01 06 06 00 00 00 00")  # SVON to SubID 6
    mm.send_frame()
    assert "存取等級 3" in rec.errors.pop()
    app.access_level = 3
    mm.send_frame()
    _until(app, lambda: serial.broadcasts and serial.broadcasts[-1].hex(" ").startswith("00 65 01 06 06"))
    assert len(rec.asked) == 1 and mm.subids.full == {6}
    mm.entry.set("00 65 01 07 06 00 00 00 00")  # SubID 7 is not connected
    mm.send_frame()
    assert "SubID 7" in rec.errors.pop()
    mm.entry.set("00 65 01 06 0A 00 00 00 32")  # JG 50 without the Multi-Drive window's limit
    mm.send_frame()
    assert "JG" in rec.errors.pop()
    mm.entry.set("11 06 01 0A 00 02")  # a write stays refused
    mm.send_frame()
    assert "FC3" in rec.errors.pop()
    for text in ("00 65 01 06 14 00 00 00 01", "00 65 01 06 1E 00 00 00 00", "00 41 01 06 65 00 00 00 00"):
        mm.entry.set(text)
        mm.send_frame()
        assert "指令碼" in rec.errors.pop() and len(rec.asked) == 1, text
    app.md_window.page.limit.set("40000")
    mm.entry.set("00 65 01 06 0A 00 00 00 32")
    mm.send_frame()
    assert "JG" in rec.errors.pop() and len(rec.asked) == 1
    app.emergency_stop()
    assert serial.broadcasts[-1].hex(" ").startswith("00 65 01 06 05") and not mm.subids.full


def test_uart_minimaster_stop_landing_before_the_broadcast_frees_the_job_subids(app, monkeypatch):
    """Esc after the job added its SubIDs but before the broadcast: its FREE went out first and emptied the
    shared set, so the stop sent again after the broadcast must name the job's own SubIDs."""
    rec = _recorder(app, monkeypatch)
    app.settings.update(backend="mock-uart", channel="mock", nodes="6")
    _connect(app)
    app.access_level = 3
    transport = app.controller.transport
    serial = transport._port
    mm = app.minimaster
    real = transport.send_raw
    fired = []

    def raced(frame, **k):
        if not fired and frame.hex(" ").startswith("00 65 01 06 06"):
            fired.append(1)
            app.stop_gen += 1
            mm._free_uart(transport)
        return real(frame, **k)

    monkeypatch.setattr(transport, "send_raw", raced)
    mm.entry.set("00 65 01 06 06 00 00 00 00")  # SVON to SubID 6
    mm.send_frame()
    _until(app, lambda: fired and serial.broadcasts[-1].hex(" ").startswith("00 65 01 06 05"))
    _pump(app, 0.2)
    sent = [b.hex(" ")[:14] for b in serial.broadcasts]
    assert sent[-2:] == ["00 65 01 06 06", "00 65 01 06 05"] and not mm.subids.full and not rec.asked[1:]


@pytest.mark.parametrize("how", ["esc", "disconnect", "quit"])
def test_uart_minimaster_free_failure_box_opens_after_the_other_stops_started(app, monkeypatch, how):
    app.settings.update(backend="mock-uart", channel="mock", nodes="6")
    _connect(app)
    mm, controller = app.minimaster, app.controller
    events, boxes, gate = [], [], threading.Event()

    def wait_for_windows(*args):
        if gate.wait(5.0):
            events.append("stop ended")

    def close_window(window):
        events.append(window)
        if how == "quit" and app.md_window in events and app.md_lite_window in events:
            gate.set()  # exit waits for the emergency pass before closing the controller

    monkeypatch.setattr(app._stops, "run_stops", wait_for_windows)
    for window in (app.md_window, app.md_lite_window):
        monkeypatch.setattr(window.page, "close_stop", lambda w=window: close_window(w))
    monkeypatch.setattr(mm, "_free_uart", lambda transport: ["SubID 6: no reply"])
    real_close = controller.close
    monkeypatch.setattr(controller, "close", lambda: events.append("close") or real_close())
    monkeypatch.setattr(
        "tkinter.messagebox.showerror",
        lambda title, text=None, **k: boxes.append((text, app.stopping(), list(events), app.controller)),
    )
    mm.subids.full.add(6)
    app.destroy = lambda: events.append("destroy")
    try:
        {"esc": app.emergency_stop, "disconnect": app.disconnect, "quit": app._quit}[how]()
        _until(app, lambda: boxes)
    finally:
        gate.set()
        del app.destroy
    text, stopping, before, connected = boxes[0]
    assert "FREE" in text and stopping == (how != "quit")
    assert app.md_window in before and app.md_lite_window in before
    assert connected is (controller if how == "esc" else None)
    if how == "quit":
        assert before.index("stop ended") < before.index("close") and "destroy" not in before
    _until(app, lambda: not app.stopping())


def test_uart_minimaster_subids_a_failed_free_left_do_not_hold_nodes_after_a_reconnect(app, monkeypatch):
    rec = _recorder(app, monkeypatch)
    app.settings.update(backend="mock-uart", channel="mock", nodes="6")
    _connect(app)
    mm = app.minimaster
    mm.subids.full.add(6)
    mm.subids.lite.add(6)
    monkeypatch.setattr(mm, "_free_uart", lambda transport: ["SubID 6: no reply"])
    app.disconnect()
    _until(app, lambda: rec.errors and app.worker._jobs.empty())
    assert "FREE" in rec.errors.pop()
    app.settings.update(backend="mock", channel="can0")
    _connect(app)
    assert app.control_holder(app.motor) is None and not mm.busy()
    mm.subids.full.add(6)
    app.set_language("en")
    _pump(app, 0.2)
    assert app.minimaster.subids.full == {6}


def test_minimaster_rpdo_net_io_x_holds_the_node_through_free_and_svoff(app, monkeypatch):
    rec = _recorder(app, monkeypatch)
    _connect(app)
    app.access_level = 3
    win, drive, m = app.minimaster, _drive(app), app.motor
    drive.ram[(9, 1)] = FWD
    drive.ram[(1, 11)] = 2
    app.controller.nmt_start(6, confirm=True)
    m.multidrive().prepare()
    win.send_frame(_multidrive_frame(6, "NET_IO", data2=1))
    _until(app, lambda: m.net_io_on and not win.in_flight)
    for frame in (_multidrive_frame(6, "FREE"), _multidrive_frame(6, "SVOFF")):
        win.send_frame(frame)
        _until(app, lambda: not win.in_flight)
        assert app.control_holder(m) is Holder.MINI_MASTER, frame
    assert not rec.errors
    drive.od[(0x3014, 0)] = 1
    app.netio.page.refresh(m)
    _until(app, lambda: app.netio.page.motion_on() and not app.netio.page._sending)
    win.send_frame(_net_io_x_download(6, 0))
    _until(app, lambda: rec.errors or not m.net_io_on)
    assert not rec.errors and drive.od[(0x3014, 0)] == 0
    assert app.control_holder(m) is None


def test_minimaster_parameter_write_is_not_sent_once_a_stop_began_at_its_range_reads(app, monkeypatch):
    from dexmart.params import ParamId

    rec = _recorder(app, monkeypatch)
    _connect(app)
    app.access_level = 3
    win, drive, m = app.minimaster, _drive(app), app.motor
    real = m._check_mask

    def stop_lands(*a):
        app.stop_gen += 1
        return real(*a)

    monkeypatch.setattr(m, "_check_mask", stop_lands)
    index, sub = ParamId.parse("09-25").address("ram")
    before = drive.ram.get((9, 25))
    win.send_frame(f"606#2B{index & 0xFF:02X}{index >> 8:02X}{sub:02X}D2040000")
    _until(app, lambda: not win.in_flight)
    assert drive.ram.get((9, 25)) == before and "已按停止" in rec.errors.pop()


@pytest.mark.parametrize("frame, mode", [("006#FFFFFFFFFFFFFFFC", 6), ("606#2B40600007000000", 5)])
def test_minimaster_level_dropped_during_prepare_sends_nothing(app, monkeypatch, frame, mode):
    from dexmart import mit

    rec = _recorder(app, monkeypatch)
    _connect(app)
    app.access_level = 3
    win, drive, m = app.minimaster, _drive(app), app.motor
    drive.ram[(1, 11)] = mode
    drive.ram[(5, 23)] = 500
    real_mit, real_cia = m.prepare, m.cia402().prepare

    def logout(real):
        def prepare():
            app.access_level = 0
            return real()

        return prepare

    monkeypatch.setattr(m, "prepare", logout(real_mit))
    monkeypatch.setattr(m.cia402(), "prepare", logout(real_cia))
    words = len(drive.controlwords)
    win.send_frame(frame)
    _until(app, lambda: not win.in_flight)
    assert mit.ENTER_MOTOR_MODE not in drive.mit_frames and len(drive.controlwords) == words
    assert not m.enable_attempted and not m.cia402().enabled
    assert "存取等級" in rec.errors.pop()


def test_minimaster_refuses_torque_modes_and_6071h(app, monkeypatch):
    """PT has the CiA 402 window's 05-23 check and torque guard; Mini-Master sends none of it."""
    from dexmart import cia402

    rec = _recorder(app, monkeypatch)
    _connect(app)
    app.access_level = 3
    win, drive, m = app.minimaster, _drive(app), app.motor
    drive.ram[(1, 11)] = 5
    for text in (
        "606#2F606000FF000000",  # 6060h = -1, Basic Joint Control
        "606#2F60600004000000",  # 6060h = 4, profile torque
        "606#2F6060000A000000",  # 6060h = 10, CST
        "606#2B71600064000000",  # 6071h = 100
        "606#2B71600000000000",  # 6071h = 0
    ):
        win.send_frame(text)
        assert "力矩" in rec.errors.pop() and not rec.asked, text
    assert drive.od[(0x6071, 0)] == 0 and drive.od[(0x6061, 0)] != cia402.BASIC_JOINT
    drive.od[(0x6061, 0)] = 0xFF  # -1, Basic Joint Control: left in torque mode by the CiA 402 window
    win.send_frame("606#2B40600006000000")  # Shutdown
    _until(app, lambda: drive.controlwords)
    win.send_frame("606#2B40600007000000")  # Switch On
    _until(app, lambda: m.cia402().enabled and drive.controlwords[-1] == cia402.SWITCH_ON)
    _pump(app, 0.2)
    assert not rec.errors
    words = len(drive.controlwords)
    win.send_frame("606#2B4060000F000000")  # Enable Operation in Basic Joint Control
    _until(app, lambda: rec.errors)
    assert "力矩" in rec.errors.pop() and len(drive.controlwords) == words
    app.emergency_stop()


def test_minimaster_holds_a_node_it_set_running_and_still_writes_its_mode(app, monkeypatch):
    """A Net IO run Mini-Master started on an axis that is not the current one is reported by control_holder;
    its own 01-11 write on that node goes out (user 2026-12-10: no interlock at level 3); X = 0 ends the run."""
    rec = _recorder(app, monkeypatch)
    app.settings["nodes"] = "6-7"
    _connect(app)
    app.access_level = 3
    win, m7 = app.minimaster, app.controller.motors[7]
    drive7 = _drive_of(app, 7)
    assert app.motor.node == 6
    drive7.ram[(9, 1)] = 1  # X0 = FWD
    win.send_frame("607#2B14300001000000")
    _until(app, lambda: drive7.od[(0x3014, 0)] == 1 and app.control_holder(m7))
    assert app.control_holder(m7) is Holder.MINI_MASTER
    win.send_frame("607#2B3D300B05000000")  # RAM 01-11 = 5 on the running node
    _until(app, lambda: drive7.ram[(1, 11)] == 5 and not win.in_flight)
    assert not rec.errors
    win.send_frame("607#2B14300000000000")  # X = 0: the run ends
    _until(app, lambda: drive7.od[(0x3014, 0)] == 0 and not win.in_flight and not app.control_holder(m7))


def test_minimaster_holds_a_node_while_its_motion_job_waits_in_the_queue(app, monkeypatch):
    rec = _recorder(app, monkeypatch)
    _connect(app)
    app.access_level = 3
    win, drive, m = app.minimaster, _drive(app), app.motor
    drive.ram[(9, 1)] = FWD
    worker_busy = threading.Event()
    app.worker.submit(lambda: worker_busy.wait(5))
    win.send_frame("606#2B14300001000000")
    _pump(app, 0.1)
    assert drive.od[(0x3014, 0)] == 0 and rec.asked
    assert app.control_holder(m) is Holder.MINI_MASTER
    worker_busy.set()
    _until(app, lambda: drive.od[(0x3014, 0)] == 1 and not win.in_flight)
    assert app.control_holder(m) is Holder.MINI_MASTER
    app.worker.submit(lambda: worker_busy.wait(5))
    worker_busy.clear()
    win.send_frame("606#2B14300000000000")
    app.emergency_stop()
    worker_busy.set()
    _until(app, lambda: drive.od[(0x3014, 0)] == 0 and not win.in_flight)
    _pump(app, 0.1)
    assert app.control_holder(m) is None


def test_minimaster_mit_run_is_reported_as_mit_until_fd(app, monkeypatch):
    from dexmart import mit

    rec = _recorder(app, monkeypatch)
    _connect(app)
    app.access_level = 3
    m, drive, win = app.motor, _drive(app), app.minimaster
    m.set_watchdog(5.0)
    win.send_frame("006#FFFFFFFFFFFFFFFC")
    _until(app, lambda: mit.ENTER_MOTOR_MODE in drive.mit_frames and not win.in_flight)
    assert m.mit_on and app.control_holder(m) is Holder.MIT
    assert app.refuse_while_controlled("寫入 05-23", m, mit_only=True)
    sent = len(drive.mit_frames)
    win.send_frame("006#7FFF7FF000000800")
    _until(app, lambda: (len(drive.mit_frames) > sent or rec.errors) and not win.in_flight)
    assert not rec.errors and app.control_holder(m) is Holder.MIT
    win.send_frame("006#FFFFFFFFFFFFFFFD")
    assert drive.mit_frames[-1] == mit.EXIT_MOTOR_MODE and not m.mit_on
    assert app.control_holder(m) is None and not win.held


@pytest.mark.parametrize("case", ["torque mode", "inverted net io x = 0"])
def test_minimaster_shows_why_the_sdk_refused(app, monkeypatch, case):
    from dexmart import cia402
    from dexmart_hmi.minimaster import _torque_refusal

    rec = _recorder(app, monkeypatch)
    _connect(app)
    app.access_level = 3
    win, drive, m = app.minimaster, _drive(app), app.motor
    drive.ram[(1, 11)] = 5
    c = m.cia402()
    c.prepare()
    inverted = f"node {m.node}: 09-16 = "  # Motor.net_io_stop_refusal
    if case == "torque mode":
        c.set_mode(cia402.PROFILE_TORQUE, confirm=True)
        frame, text = "606#2B4060000F000000", _torque_refusal()
    else:
        drive.ram[(9, 16)] = 1
        frame, text = "606#2B14300000000000", inverted
    words, mode = list(drive.controlwords), drive.od[(0x6060, 0)]
    win.send_frame(frame)
    _until(app, lambda: rec.errors)
    assert f"SafetyError: {text}" in rec.errors.pop()
    assert drive.controlwords == words and drive.od[(0x6060, 0)] == mode and drive.od[(0x3014, 0)] == 0
    assert not win.held


def test_minimaster_refused_command_after_an_earlier_run_leaves_no_hold(app, monkeypatch):
    """The SDK flags stay set after an earlier run (motion_sent is never cleared): a refused JG or a mode
    change that energizes nothing must not count as a Mini-Master run."""
    rec = _recorder(app, monkeypatch)
    _connect(app)
    app.access_level = 3
    win, drive, m = app.minimaster, _drive(app), app.motor
    drive.ram[(1, 11)] = 2
    app.controller.nmt_start(6, confirm=True)
    md = m.multidrive()
    md.prepare()
    md.set_speed_limit(100)
    md.svon(confirm=True)
    md.free()
    assert md.motion_sent
    win.send_frame("206#0A00006500")  # JG 101: above the limit
    _until(app, lambda: rec.errors)
    assert rec.errors.pop() and not win.held and app.control_holder(m) is None
    drive.ram[(1, 11)] = 5
    win.send_frame("606#2F60600001000000")  # 6060h = 1: sent, nothing energized
    _until(app, lambda: drive.od[(0x6060, 0)] == 1)
    _pump(app, 0.2)
    assert not rec.errors and not win.held


def test_minimaster_ends_a_segmented_upload_it_started(app):
    from dexmart_hmi.minimaster import parse_cansend, plan

    _connect(app)
    sent = []
    app.controller.session.tap = lambda d, f: sent.append((d, f.can_id, f.data[:1]))
    reply = plan(app.controller, parse_cansend("606#4008100000000000"))[2]()  # 1008h device name: segmented
    assert reply[0] & 0x02 == 0 and ("tx", 0x606, b"\x80") in sent  # client abort, as SdoClient sends
    assert app.motor.read_raw("01-11", "ram") == 6  # the next SDK read is clean


def test_multidrive_motion_from_both_windows_to_one_drive_is_refused(app, monkeypatch):
    errors = []
    monkeypatch.setattr(app, "confirm", lambda *a, **k: True)
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda *a, **k: errors.append(a[1]))
    _connect(app)
    drive = _drive(app)
    drive.ram[(1, 11)] = 2
    app.controller.nmt_start(6, confirm=True)
    lite, full = app.md_lite_window, app.md_window
    lite.show()
    full.show()
    lite.page.rows[0]["cmd"].set(dict(lite.page.commands)["SVON"])
    lite.page.send_commands()
    _until(app, lambda: not lite.page._busy and app.motor.multidrive_lite().motion_sent)
    full.page.rows[0]["cmd"].set(dict(full.page.commands)["SVON"])
    sent = len(drive.rpdo_log)
    full.page.send_commands()
    assert "另一個 Multi-Drive 視窗" in errors[-1] and len(drive.rpdo_log) == sent
    lite._close()  # FREE from the Lite window, then the other window may send
    full.page.send_commands()
    _until(app, lambda: not full.page._busy and app.motor.multidrive().motion_sent)
    full._close()


def test_multidrive_istop_all_stops_the_rest_of_a_running_send(multi, monkeypatch):
    app, page, gate = _md_two_axes(multi, monkeypatch)
    d6, d7 = (app.controller.transport.drives[n] for n in (6, 7))
    page.send_commands()
    _until(app, lambda: _jg_sent(d6))
    page.stop_all()
    gate.set()
    _until(app, lambda: not page._busy)
    assert _jg_sent(d7) == []  # the second JG never went out
    assert d6.rpdo_log[-1][1][(0x3051, 1)] == 0  # ISTOP
    assert "已按停止" in page.sent.get("1.0", "end")


def test_multidrive_close_during_a_send_frees_what_it_sent(multi, monkeypatch):
    app, page, gate = _md_two_axes(multi, monkeypatch)
    d6, d7 = (app.controller.transport.drives[n] for n in (6, 7))
    page.send_commands()
    _until(app, lambda: _jg_sent(d6))
    app.md_window._close()
    gate.set()
    _until(app, lambda: not page._busy)
    assert _jg_sent(d7) == [] and d6.rpdo_log[-1][1][(0x3051, 1)] == 5  # FREE


def test_multidrive_refusal_mid_send_reports_the_rows_that_went_out(multi, monkeypatch):
    errors = []
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda *a, **k: errors.append(a[1]))
    app, page, gate = _md_two_axes(multi, monkeypatch)
    gate.set()
    obj7 = app.controller.motors[7].multidrive()

    def refuse(*a, **k):
        raise SafetyError("refused by the SDK")

    monkeypatch.setattr(obj7, "jog", refuse)
    page.send_commands()
    _until(app, lambda: not page._busy)
    sent = page.sent.get("1.0", "end")
    assert "Node 6  JG" in sent and "Node 7  JG" in sent and "refused by the SDK" in errors[-1]


def test_multidrive_istop_all_reaches_drives_no_longer_in_the_rows(multi, monkeypatch):
    app, page, gate = _md_two_axes(multi, monkeypatch)
    gate.set()
    d7 = app.controller.transport.drives[7]
    page.send_commands()
    _until(app, lambda: not page._busy and _jg_sent(d7))
    page.count.set("1")
    page._enable_rows()
    page.stop_all()
    assert d7.rpdo_log[-1][1][(0x3051, 1)] == 0


def test_cia402_enable_confirm_lists_only_the_limits_the_mode_applies(cia):
    from dexmart_hmi.pages import Cia402Page

    text = Cia402Page._limits_text
    assert "加減速" in text("pv", 1000, 2000, 100) and "力矩" not in text("pv", 1000, 2000, 100)
    assert "力矩上限 100‰" in text("pt", 1000, 2000, 100) and "加減速" not in text("pt", 1000, 2000, 100)
    assert "速度上限 1000 inc/s" in text("pt", 1000, 2000, 100) and "Kp = Ks = 0" in text(
        "pt", 1000, 2000, 100
    )
    assert "加減速" not in text("hm", 1000, 2000, 100) and "250" in text("hm", 1000, 2000, 100)


def test_multidrive_exclusivity_is_checked_again_on_the_worker(app, monkeypatch):
    errors = []
    monkeypatch.setattr(app, "confirm", lambda *a, **k: True)
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda *a, **k: errors.append(a[1]))
    _connect(app)
    drive = _drive(app)
    drive.ram[(1, 11)] = 2
    app.controller.nmt_start(6, confirm=True)
    lite, full = app.md_lite_window, app.md_window
    lite.page.rows[0]["cmd"].set(dict(lite.page.commands)["SVON"])
    full.page.rows[0]["cmd"].set(dict(full.page.commands)["SVON"])
    lite.page.send_commands()
    full.page.send_commands()  # queued behind the Lite send, before Lite marked node 6
    _until(app, lambda: not lite.page._busy and not full.page._busy)
    assert lite.page.driven == {6} and full.page.driven == set()
    assert "另一個 Multi-Drive 視窗" in errors[-1]
    lite._close()
    assert lite.page.driven == set()
    full.page.send_commands()
    _until(app, lambda: not full.page._busy and full.page.driven == {6})
    full._close()


def test_cia402_enable_ignores_blank_fields_the_mode_does_not_use(cia):
    app = cia.app
    _ready(cia)
    page = _page(app)
    _set(page.torque_pm, "")
    page.pick_mode("pv")
    _enable(cia)  # PV does not use the torque cap
    assert not cia.warnings and "力矩" not in cia.asked[-1]
    page.do_disable_voltage()
    _until(app, lambda: not app.motor.cia402().enabled)
    page.pick_mode("pt")
    page.do_enable()
    assert "力矩上限" in cia.warnings[-1]
    _set(page.torque_pm, "100")
    _set(page.vmax_inc, "")  # bench 2026-11-11 in CST (here PT): a blank vmax blocked Enable
    _set(page.acc_inc, "")
    n = len(cia.warnings)
    _enable(cia)
    assert len(cia.warnings) == n and app.motor.cia402().enabled
    page.do_disable_voltage()
    _until(app, lambda: not app.motor.cia402().enabled)


def test_cia402_velocity_stays_until_zero_or_a_stop(cia):
    """User 2026-11-12: the 3 s auto zero was for testing only."""
    app = cia.app
    drive = _ready(cia)
    page = _page(app)
    page.pick_mode("pv")
    _enable(cia)
    _set(page.inputs["pv"], "300")
    page.do_setpoint()
    assert "一直維持" in cia.asked[-1] and "秒後" not in cia.asked[-1]
    _until(app, lambda: drive.od[(0x606C, 0)] == 300 and not page._busy)
    end = time.monotonic() + 1.0
    while time.monotonic() < end:
        app.update()
        time.sleep(0.02)
    assert drive.od[(0x606C, 0)] == 300  # nothing sets it back
    page.do_setpoint(zero=True)
    _until(app, lambda: drive.od[(0x606C, 0)] == 0 and not page._busy)


def test_cia402_zero_is_sent_even_while_a_set_point_is_on_its_way(cia):
    app = cia.app
    drive = _ready(cia)
    page = _page(app)
    page.pick_mode("pv")
    _enable(cia)
    _set(page.inputs["pv"], "300")
    page.do_setpoint()
    page.do_setpoint(zero=True)  # clicked before the first job finished
    _until(app, lambda: not page._busy and drive.od[(0x606C, 0)] == 0)
    assert not any("還沒完成" in w for w in cia.warnings)


def test_cia402_zero_that_fails_ends_in_a_quick_stop(cia, monkeypatch):
    from dexmart.errors import SdoTimeoutError

    app = cia.app
    drive = _ready(cia)
    page = _page(app)
    page.pick_mode("pv")
    _enable(cia)
    _set(page.inputs["pv"], "300")
    page.do_setpoint()
    _until(app, lambda: drive.od[(0x606C, 0)] == 300 and not page._busy)
    c = app.motor.cia402()

    def lost():
        raise SdoTimeoutError("60FFh timed out, result unknown")

    monkeypatch.setattr(c, "zero_velocity", lost)
    page.do_setpoint(zero=True)
    _until(
        app, lambda: cia.errors and c.stopped, timeout=4
    )  # the zero failed: quick stop, not a running axis
    _until(app, lambda: drive.controlwords[-1:] == [0x02])  # quick stop on the wire
    assert "SdoTimeoutError" in cia.errors[-1]


def test_language_change_is_refused_while_a_multidrive_window_drives_a_node(app, monkeypatch):
    warned = []
    monkeypatch.setattr("tkinter.messagebox.showwarning", lambda *a, **k: warned.append(a[1]))
    _connect(app)
    page = app.md_lite_window.page
    page.driven.add(6)
    app.set_language("en")
    assert warned and "Multi-Drive" in warned[-1] and app.md_lite_window.page is page
    page.driven.clear()


@pytest.mark.parametrize("path", ["configure", "tool", "calc", "file row"])
def test_writes_are_refused_when_minimaster_takes_the_axis_while_their_confirm_is_open(
    app, monkeypatch, path
):
    from dexmart_hmi.app import AdvancedDialog
    from dexmart_hmi.minimaster import RunKind
    from dexmart_hmi.pages import CalcDialog, FileWindow

    _connect(app)
    m, win = app.motor, app.minimaster
    calls = []
    monkeypatch.setattr(m, "configure", lambda **k: calls.append("configure"))
    monkeypatch.setattr(m, "write_raw", lambda *a, **k: calls.append("write_raw"))

    def answer(*a, **k):
        win.pending.append((m.node, RunKind.NET_IO))
        return True

    monkeypatch.setattr(app, "confirm", answer)
    monkeypatch.setattr(app, "ask", answer)
    monkeypatch.setattr(app, "warn", lambda *a, **k: calls.append("refused"))
    window = None
    if path == "configure":
        app.configure_drive()
    elif path == "tool":
        window = AdvancedDialog(app, app)
        window._tool("tool", "text", lambda _m: calls.append("tool"))
    elif path == "calc":
        window = CalcDialog(app, "01-11", {"eep": 6, "ram": 6})
        window.target.set("eep")
        window._ok()
    else:
        window = FileWindow(app, "test.json", {"eep": m.read_all("eep")})
        window.tree.selection_set("01-11")
        window._write_one(None)
    _pump(app, 0.3)
    assert calls == ["refused"]
    win.pending.clear()
    if window is not None and window.winfo_exists():
        window.destroy()


def test_language_change_is_refused_while_minimaster_has_a_job_or_a_run(app, monkeypatch):
    rec = _recorder(app, monkeypatch)
    notes = []
    monkeypatch.setattr(app, "warn", lambda title, text, *a, **k: notes.append(text))
    _connect(app)
    app.access_level = 3
    win, drive = app.minimaster, _drive(app)
    drive.ram[(9, 1)] = FWD
    worker_busy = threading.Event()
    app.worker.submit(lambda: worker_busy.wait(5))
    win.send_frame("606#2B14300001000000")
    app.set_language("en")
    assert "Mini-Master" in notes.pop() and app.minimaster is win
    worker_busy.set()
    _until(app, lambda: drive.od[(0x3014, 0)] == 1 and not win.in_flight)
    app.set_language("en")
    assert "Mini-Master" in notes.pop() and app.minimaster is win and not rec.errors
    app.emergency_stop()
    _until(app, lambda: drive.od[(0x3014, 0)] == 0 and not win.busy())
    app.set_language("en")
    _pump(app, 0.2)
    assert app.minimaster is not win
    app.set_language("zh_TW")
    _pump(app, 0.2)


def test_multidrive_close_while_a_command_is_going_out_leaves_nothing_driven(multi, monkeypatch):
    import threading

    from dexmart_hmi import multidrive_window

    app, page, gate = _md_two_axes(multi, monkeypatch)
    gate.set()  # the echo wait is not the point here
    inside, go = threading.Event(), threading.Event()
    real = multidrive_window.send_row

    def slow(obj, row, stop=None):
        real(obj, row, stop)
        inside.set()
        go.wait(5)  # the window closes between the frame and the bookkeeping

    monkeypatch.setattr(multidrive_window, "send_row", slow)
    page.send_commands()
    _until(app, inside.is_set)
    app.md_window._close()
    go.set()
    _until(app, lambda: not page._busy)
    assert page.driven == set()


def test_multidrive_confirm_shows_the_position_the_two_words_make(app, monkeypatch):
    confirms = []
    monkeypatch.setattr(app, "confirm", lambda *a, **k: confirms.append(a[1]) and False)
    _connect(app)
    page = app.md_window.page
    labels = dict(page.commands)
    page.rows[0]["cmd"].set(labels["CMR"])
    page.rows[0]["d1"].set("0")
    page.rows[0]["d2"].set("-100")  # low word only: +65436, not -100
    page.send_commands()
    assert "65436" in confirms[-1]


def test_dialogs_without_a_parent_open_over_the_window_in_use(app, monkeypatch):
    from tkinter import messagebox

    from dexmart_hmi import theme

    seen = []
    monkeypatch.setattr(theme, "_show_dialog", lambda *a, **k: seen.append(k.get("parent")) or "yes")
    _connect(app)
    app.open_cia402()
    monkeypatch.setattr(
        app, "focus_get", lambda: app.cia402.page.enable_btn
    )  # the operator clicked in that window
    messagebox.askyesno("t", "m")
    assert seen == [app.cia402]
    messagebox.showinfo("t", "m", parent=app)  # an explicit parent is kept
    assert seen[-1] is app


def test_copy_leaves_out_offsets_and_position_calibration_by_default(app):
    from dexmart_hmi.copy_params import offset_ids

    _connect(app)
    ids = offset_ids(app.motor.catalog)
    assert {"01-07", "01-16", "08-14", "01-23", "01-24"} <= set(
        ids
    )  # 01-23/24 differ per motor (bench 11-12)


def test_multidrive_rows_all_go_out_before_the_first_echo_wait(multi, monkeypatch):
    app, page, gate = _md_two_axes(multi, monkeypatch)
    gate.set()
    d6, d7 = (app.controller.transport.drives[n] for n in (6, 7))
    order = []
    for n in (6, 7):
        obj = app.controller.motors[n].multidrive()
        real = obj.wait_echo
        monkeypatch.setattr(
            obj,
            "wait_echo",
            lambda *a, real=real: order.append((len(_jg_sent(d6)), len(_jg_sent(d7)))) or real(*a),
        )
    page.send_commands()
    _until(app, lambda: not page._busy)
    assert order and order[0] == (1, 1)  # both JG frames were out when the first wait began
    page.stop_all()


def test_multidrive_picking_a_command_without_data_clears_the_data(app):
    _connect(app)
    page = app.md_window.page
    labels = dict(page.commands)
    row = page.rows[0]
    row["cmd"].set(labels["JG"])
    row["d1"].set("5")
    row["d2"].set("60")
    page._clear_data(0)
    assert (row["d1"].get(), row["d2"].get()) == ("0", "60")  # JG keeps its speed, Data1 must be 0
    row["cmd"].set(labels["FREE"])
    page._clear_data(0)
    assert (row["d1"].get(), row["d2"].get()) == ("0", "0")
    row["cmd"].set(labels["CMR"])
    row["d1"].set("1")
    page._clear_data(0)
    assert row["d1"].get() == "1"  # position commands use both words


def test_cia402_window_grows_when_the_status_text_gets_long(cia):
    app = cia.app
    _ready(cia)
    page = _page(app)
    page.pick_mode("pv")
    app.cia402.geometry(f"{app.cia402.winfo_reqwidth()}x{app.cia402.winfo_reqheight()}")
    _pump(app, 0.3)
    _enable(cia)  # the offset text appears: the status column gets wider
    _pump(app, 0.6)
    app.cia402.update_idletasks()
    assert app.cia402.winfo_width() >= app.cia402.winfo_reqwidth()  # nothing in the set-point row is cut off


def test_cia402_torque_modes_show_and_log_the_torque_readings(cia, tmp_path):
    from dexmart_hmi.pages import cia402_log_path

    app = cia.app
    drive = _ready(cia)
    page = _page(app)
    assert page.readout["torque"].cget("text") == "—"
    _enable_mode(cia, "pt")
    drive.od[(0x6074, 0)], drive.od[(0x6077, 0)], drive.od[(0x6078, 0)], drive.od[(0x60CC, 0)] = 50, 48, 47, 2
    _until(app, lambda: page.readout["torque"].cget("text").startswith("50 / 48 / 47"))
    assert "60CCh = 02h" in page.readout["torque"].cget("text")
    assert "tq demand=50 actual=48 current=47 lim=02h" in cia402_log_path().read_text()
    page.do_disable_voltage()
    _until(app, lambda: not app.motor.cia402().enabled)


def test_cia402_torque_reading_of_another_size_does_not_break_the_poll(cia):
    from dexmart_hmi.pages import cia402_log_path

    app = cia.app
    drive = _ready(cia)
    page = _page(app)
    drive.od_size[(0x60CC, 0)] = 1  # bench 2026-11-12: the drive's 60CCh size was not the one in the manual
    _enable_mode(cia, "pt")
    _pump(app, 0.8)
    assert page.readout["state"].cget("text") == "operation_enabled"  # the main readings keep coming
    assert page.readout["torque"].cget("text") == "—" and "poll_error" not in cia402_log_path().read_text()
    page.do_disable_voltage()
    _until(app, lambda: not app.motor.cia402().enabled)


def test_cia402_torque_guard_fades_the_torque_near_the_speed_limit(cia, monkeypatch):
    """Basic Joint Control has no damping (bench 2026-11-12): the window scales 6071h down itself."""
    page, sent, error, _words = _torque_guard(cia, monkeypatch, 0)
    assert sent == [100] and error is None  # standstill: the full torque (the closing 0 is zero_torque)
    page, sent, error, _words = _torque_guard(cia, monkeypatch, 80000)
    assert 30 <= max(sent) <= 50  # 80 % of the limit: (100000 - 80000) / 50000 of 100
    page, sent, error, _words = _torque_guard(cia, monkeypatch, -80000)
    assert max(sent) == 100  # turning against the torque: nothing to limit
    page, sent, error, _words = _torque_guard(cia, monkeypatch, -80000, target=-100)
    assert -50 <= min(sent) <= -30 and max(sent) <= 0  # the same limit for a negative torque


def test_cia402_torque_guard_trips_above_the_limit_and_quick_stops(cia, monkeypatch):
    page, sent, error, words = _torque_guard(cia, monkeypatch, 200000)
    assert isinstance(error, SafetyError) and "1.5" in str(error) and sent == []
    assert words[-1] == 0x02  # quick stop


def test_cia402_pt_ramps_the_torque(cia, monkeypatch):
    page, sent, error, _words = _torque_guard(cia, monkeypatch, 0, slope=200)
    assert sent == sorted(sent) and len(sent) > 5 and error is None
    # 200 per mille/s: checked against the time of each write, not a fixed 0.3 s (a late timer under load
    # gave 61 once); the target 100 is not reached in this run
    assert all(v <= 200 * t + 1 for v, t in zip(sent, page.sent_at, strict=True)) and max(sent) < 100


def test_cia402_torque_guard_zeroes_and_quick_stops_when_a_read_fails(cia, monkeypatch):
    """Reviewer 2026-11-12: an SDO timeout inside the run left 6071h at the last value."""
    page, sent, error, words = _torque_guard(cia, monkeypatch, 0, fail_at=4)
    assert isinstance(error, SdoTimeoutError) and sent == [100] and words[-1] == 0x02


def test_cia402_halt_while_a_torque_is_on_zeroes_it(cia):
    """Bench 2026-11-12: Halt keeps operation enabled and does not brake in Basic Joint Control, so the guard
    writes 6071h = 0 after any stop; the refused next write is a normal end, not an error box."""
    app = cia.app
    drive = _ready(cia)
    page = _page(app)
    _enable_mode(cia, "pt")
    _set(page.inputs["pt"], "80")
    page.do_setpoint()
    _until(app, lambda: drive.od[(0x6071, 0)] == 80)
    page.do_halt()
    c = app.motor.cia402()
    # the Halt goes out on its own thread while the guard writes the 0: either may finish first (the assert
    # on `stopped` right after the 0 failed once in three runs, 2026-11-16)
    _until(app, lambda: drive.od[(0x6071, 0)] == 0 and not page._tq_running and c.stopped)
    assert not cia.errors
    page.do_disable_voltage()
    _until(app, lambda: not app.motor.cia402().enabled)


def test_cia402_torque_guard_ends_quietly_when_a_stop_beats_its_next_write(cia, monkeypatch):
    """Bench 2026-11-12: Halt during a torque run raised "a stop was sent" from the next set_torque, and the
    error box held the window for 19 s."""
    app = cia.app
    drive = _ready(cia)
    page = _page(app)
    _enable_mode(cia, "pt")
    c = app.motor.cia402()
    send = c.set_torque

    def halt_first(value, confirm=False):
        c.halt()  # the stop lands between the loop check and the write
        return send(value, confirm=confirm)

    monkeypatch.setattr(c, "set_torque", halt_first)
    page._tq_target, page._tq_running = 100, True
    page._torque_guard(app.motor, c, 100000, FAST_SLOPE, app.stop_gen)
    assert drive.od[(0x6071, 0)] == 0 and c.stopped and page._stop_error is None and not page._tq_running
    page.do_disable_voltage()
    _until(app, lambda: not c.enabled)


def test_cia402_zero_during_the_ramp_cap_read_ends_the_ramp_quietly(cia, monkeypatch):
    app = cia.app
    drive = _ready(cia)
    page = _page(app)
    _enable_mode(cia, "pt")
    c = app.motor.cia402()
    read = c.read_object
    landed = []

    def read_object(index, sub=0):
        if index == 0x6072 and not landed:
            landed.append(True)
            page._tq_target = 0
            c.zero_torque()  # the zero lands while the cap read is under way
        return read(index, sub)

    monkeypatch.setattr(c, "read_object", read_object)
    page._tq_target, page._tq_running = 100, True
    page._torque_guard(app.motor, c, 100000, FAST_SLOPE, app.stop_gen)
    assert drive.od[(0x6071, 0)] == 0 and page._stop_error is None and not page._tq_running
    assert not c.stopped and drive.od[(0x6040, 0)] != 0x02
    page.do_disable_voltage()
    _until(app, lambda: not c.enabled)


def test_cia402_a_torque_failure_is_shown_as_a_box(cia, monkeypatch):
    app = cia.app
    _ready(cia)
    page = _page(app)
    _enable_mode(cia, "pt")
    c = app.motor.cia402()
    monkeypatch.setattr(c, "position", lambda: (_ for _ in ()).throw(SdoTimeoutError("6064h timed out")))
    _set(page.inputs["pt"], "50")
    page.do_setpoint()
    _until(app, lambda: cia.errors and not page._tq_running)
    assert "SdoTimeoutError" in cia.errors[-1] and c.stopped
    page.do_disable_voltage()
    _until(app, lambda: not c.enabled)


def test_cia402_window_shows_only_the_limits_of_the_mode_and_keeps_the_notes_in_a_box(cia, monkeypatch):
    """User 2026-11-12: too much explanation in the window. One line per mode; the record is behind 說明."""
    from dexmart_hmi.pages import CIA402_MODES

    app = cia.app
    _ready(cia)
    page = _page(app)
    entries = (
        page.window_inc,
        page.vmax_inc,
        page.acc_inc,
        page.torque_pm,
        page.tq_vmax_inc,
        page.hm_timeout_s,
        page.hm_travel_inc,
    )

    def shown():
        return [e for e in entries if e.winfo_manager()]

    page.pick_mode("pt")
    assert shown() == [page.torque_pm, page.tq_vmax_inc]
    page.pick_mode("pv")
    assert shown() == [page.vmax_inc, page.acc_inc]
    page.pick_mode("hm")
    assert shown() == [page.vmax_inc, page.hm_timeout_s, page.hm_travel_inc]
    page.pick_mode("pp")
    assert shown() == [page.window_inc, page.vmax_inc, page.acc_inc]
    assert all(len(m[4]) < 50 for m in CIA402_MODES)  # the line under the set-point stays one line
    assert not any("PJI" in m[3] or "實機" in m[3] for m in CIA402_MODES)  # user 2026-12-07: no bench records
    page.pick_mode("pt")
    page.do_info()  # its own window (user 2026-11-12: the message box was cramped and could not be resized)
    first = page._info
    notes = first.text.get("1.0", "end")
    assert "6060h = -1" in first.title() and "Basic Joint Control" in notes and "07-21" in notes
    assert "絕對位置" not in notes and first.text.cget("wrap") == "word" and first.resizable() == (True, True)
    page.pick_mode("pp")
    page.do_info()
    assert not first.winfo_exists() and "絕對位置" in page._info.text.get("1.0", "end")
    page._info.destroy()


def test_cia402_a_torque_zero_that_fails_after_halt_ends_in_disable_voltage(cia, monkeypatch):
    """Reviewer 2026-11-12: after a Halt the failed 6071h = 0 sent no stop (a stop was already recorded), the
    SDK blocked every later write, and Halt does not brake in Basic Joint Control."""
    app = cia.app
    drive = _ready(cia)
    page = _page(app)
    _enable_mode(cia, "pt")
    c = app.motor.cia402()
    _set(page.inputs["pt"], "80")
    page.do_setpoint()
    _until(app, lambda: drive.od[(0x6071, 0)] == 80)
    monkeypatch.setattr(c, "zero_torque", lambda: (_ for _ in ()).throw(SdoTimeoutError("6071h timed out")))
    sent = len(drive.controlwords)
    page.do_halt()
    _until(app, lambda: cia.errors and not page._tq_running)
    _until(app, lambda: 0x00 in drive.controlwords[sent:] and app.worker._jobs.empty())
    assert decode_state(drive.od[(0x6041, 0)]) == "switch_on_disabled"
    # The guard thread and the worker's halt race. Disable Voltage last: acknowledged, not enabled. The halt
    # after it: a quick stop (no transition from switch on disabled), and the SDK keeps `enabled` set.
    words = drive.controlwords[sent:]
    assert (words[-1] == 0x00 and not c.enabled) or words[-2:] == [0x00, 0x02]
    assert "SdoTimeoutError" in cia.errors[-1]


def test_cia402_torque_is_refused_after_a_stop_until_the_next_enable(cia):
    app = cia.app
    drive = _ready(cia)
    page = _page(app)
    _enable_mode(cia, "pt")
    page.do_halt()
    _until(app, lambda: app.motor.cia402().stopped)
    asked = len(cia.asked)
    _set(page.inputs["pt"], "50")
    page.do_setpoint()
    assert "Disable Voltage" in cia.warnings[-1] and len(cia.asked) == asked and not page._tq_running
    assert drive.od[(0x6071, 0)] == 0
    page.do_disable_voltage()
    _until(app, lambda: not app.motor.cia402().enabled)


def test_mit_target_outside_the_shown_range_is_refused_not_clipped(app):
    _connect(app)
    page = app.mit.page
    sent = []
    page.streamer = SimpleNamespace(set_target=lambda *t: sent.append(t), running=True, stop=lambda: None)
    try:
        page.vars["vel"].set(17.5)  # 1.75 mistyped: the spinbox does not limit typed text
        page._push()
        assert sent == [] and "17.5" in page.range_note.cget("text")
        page.vars["vel"].set(1.5)
        page._push()
        assert sent[-1][1] == 1.5 and page.range_note.cget("text") == ""
        page.vars["kp"].set(500.0)  # inside the protocol range, outside the window's
        assert page._checked_target() is None and "Kp" in page.range_note.cget("text")
    finally:
        page.streamer = None


def test_eep_write_asks_first_with_the_node_and_both_values(app, monkeypatch):
    from dexmart_hmi.pages import CalcDialog

    _connect(app)
    params = app.pages["params"]
    _until(app, lambda: params.values.get("eep", {}).get("05-30") is not None, 10.0)
    drive, asked, answer = _drive(app), [], [False]
    monkeypatch.setattr(
        "tkinter.messagebox.askyesno", lambda title, text, **k: asked.append(text) or answer[0]
    )
    before = drive.eep[(5, 30)]
    d = CalcDialog(app, "05-30", {"eep": before, "ram": before})
    d.target.set("eep")
    d.display.set(str(before ^ 1))
    d._ok()
    _pump(app, 0.5)
    assert "Node 6" in asked[0] and f"{before} → {before ^ 1}" in asked[0]
    assert drive.eep[(5, 30)] == before and d.winfo_exists()  # No: nothing written, the keypad stays open
    answer[0] = True
    d._ok()
    _until(app, lambda: drive.eep[(5, 30)] == before ^ 1)
    d = CalcDialog(app, "09-19", {"eep": 6, "ram": 6})  # the node id says what the next power-on does
    d.target.set("eep")
    d.display.set("7")
    answer[0] = False
    d._ok()
    assert "Node ID" in asked[-1] and drive.eep[(9, 19)] == 6
    d.destroy()


def test_file_write_backs_up_first_and_says_what_it_changes(multi, monkeypatch, tmp_path):
    from dexmart.snapshot import Snapshot
    from dexmart_hmi import copy_params
    from dexmart_hmi.pages import FileWindow

    asked, infos, answer = [], [], [False]
    monkeypatch.setattr(
        "tkinter.messagebox.askyesno", lambda title, text, **k: asked.append(text) or answer[0]
    )
    monkeypatch.setattr("tkinter.messagebox.showinfo", lambda title, text, **k: infos.append(text))
    drive = multi.controller.transport.drives[6]
    old = drive.eep[(1, 4)]
    snap = Snapshot("eep", {"01-04": old + 1, "01-23": drive.eep[(1, 23)] + 5}, firmware="OTHER V9")
    multi.access_level = 3  # 01-23 is engineer-level: level 0 leaves it out of the write
    window = FileWindow(multi, "other.json", {"eep": snap})
    window.write_all()
    _until(multi, lambda: asked)
    (backup,) = copy_params.backup_dir().glob("eep-node6-*.json")
    assert str(backup) in asked[0] and "OTHER V9" in asked[0] and "01-23" in asked[0]  # another motor's file
    _pump(multi, 0.3)
    assert drive.eep[(1, 4)] == old  # No: the backup stays, nothing is written
    answer[0] = True
    window.write_all()
    _until(multi, lambda: drive.eep[(1, 4)] == old + 1)
    same = FileWindow(multi, "same.json", {"eep": Snapshot("eep", {"01-04": old + 1})})
    same.write_all()
    _until(multi, lambda: infos)
    assert len(asked) == 2  # a file equal to the drive asks nothing
    window.destroy()
    same.destroy()


def test_emergency_stop_says_when_a_cia402_stop_was_not_acknowledged(app, monkeypatch):
    _connect(app)
    errors = []
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda title, text, **k: errors.append(text))
    c = app.motor.cia402()
    c.enabled = True  # as after an Enable whose Disable Voltage then gets no reply
    monkeypatch.setattr(app.controller, "run_stops", lambda motors: {})
    app.emergency_stop()
    _until(app, lambda: errors)
    assert "Node 6" in errors[0] and "Disable Voltage" in errors[0]
    c.enabled = False


def test_set_zero_and_configure_are_refused_while_mit_holds_the_axis(app, monkeypatch):
    _connect(app)
    warnings, asked = [], []
    monkeypatch.setattr("tkinter.messagebox.showwarning", lambda title, text, **k: warnings.append(text))
    monkeypatch.setattr(app, "confirm", lambda *a, **k: asked.append(a) or False)
    page = app.mit.page
    page.streamer = SimpleNamespace(set_target=lambda *t: None, running=True, stop=lambda: None)
    try:
        page.set_zero()
        app.configure_drive()
        assert warnings == [] and asked == []  # no box while MIT runs: it would hide the stop button
        assert "MIT" in app.status_label.cget("text")  # Configure's refusal, after Set Zero's
    finally:
        page.streamer = None
    app.configure_drive()
    assert len(asked) == 1  # idle: the usual confirm


def test_error_text_says_what_happened_and_what_to_do(app):
    text = worker.describe(SdoTimeoutError("node 6: 6040h timed out"))
    assert text.startswith("驅動器沒有回應。請檢查") and text.endswith(
        "SdoTimeoutError: node 6: 6040h timed out"
    )
    blocked = SafetyError("node 6: an earlier write ended with its result unknown; create a new Controller")
    assert "重新連線" in worker.describe(blocked) and "Controller" in worker.describe(blocked)
    assert worker.brief(TransportError("CAN send failed")) == "轉接器或 CAN 介面出錯（CAN send failed）"
    uart = worker.describe(OSError("Modbus slave 255: no answer"))  # wrong baud, slave or protocol
    assert uart.startswith("驅動器沒有回應") and "鮑率" in uart and "CAN" not in uart.split("\n")[0]
    silent = StaleStateError("node 1: no MIT feedback within 0.3s")  # bench 2026-11-19: 01-11 not applied yet
    assert worker.brief(silent) == "驅動器沒有回傳 MIT 回授（node 1: no MIT feedback within 0.3s）"
    assert "重新上電" in worker.describe(silent) and "未預期" not in worker.describe(silent)
    tripped = worker.describe(StaleStateError("node 1: no MIT feedback in the last 0.1s"))
    assert tripped.startswith("驅動器沒有回傳 MIT 回授。請檢查馬達電源與 CAN 線")
    # a CiA 402 state that does not arrive is answered over a working CAN link: no "check the cable" advice
    fault = worker.describe(
        StaleStateError("CiA 402 state stayed 'fault'; expected 'operation_enabled' within 2.0s")
    )
    assert "CAN 線" not in fault and "01-11" not in fault


def test_tool_windows_and_confirms_name_the_axis(multi, monkeypatch):
    asked = []
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda title, text, **k: asked.append(text) or False)
    monkeypatch.setattr("tkinter.messagebox.showwarning", lambda *a, **k: None)
    assert "Node 6" in multi.mit.title() and "Node 6" in multi.cia402.title()
    multi.select_axis(7)
    _pump(multi, 0.5)
    assert multi.mit.title().endswith("Node 7") and multi.cia402.title().endswith("Node 7")
    multi.confirm("Dynamic", "go?")
    assert asked[0] == "Node 7\n\ngo?"


def test_net_io_window_warns_before_hiding_an_input_that_runs_the_motor(multi, monkeypatch):
    asked, warnings, answer = [], [], [False]
    monkeypatch.setattr(
        "tkinter.messagebox.askyesno", lambda title, text, **k: asked.append(text) or answer[0]
    )
    monkeypatch.setattr("tkinter.messagebox.showwarning", lambda title, text, **k: warnings.append(text))
    page = multi.netio.page
    page.motion_bits, page._drive_x = {2}, 0b100
    multi.netio.deiconify()
    multi.netio._close()
    assert asked and multi.netio.state() == "normal"  # No: the window stays
    multi.select_axis(7)
    assert warnings and multi.motor.node == 6
    page._drive_x = 0
    multi.netio._close()
    assert len(asked) == 1 and multi.netio.state() == "withdrawn"


def test_multidrive_close_says_when_free_did_not_go_out(multi, monkeypatch):
    errors = []
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda title, text, **k: errors.append(text))

    def broken():
        raise TransportError("CAN send failed")

    page = multi.md_window.page
    monkeypatch.setattr(page, "_stop_targets", lambda keep: [(6, SimpleNamespace(free=broken))])
    multi.md_window._close()
    assert "Node 6" in errors[0] and "切斷馬達電源" in errors[0] and multi.md_window.state() == "withdrawn"


def test_file_write_is_called_off_by_a_stop_during_the_backup_read(multi, monkeypatch):
    from dexmart.snapshot import Snapshot
    from dexmart_hmi.pages import FileWindow

    asked = []
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda title, text, **k: asked.append(text) or True)
    drive = multi.controller.transport.drives[6]
    old = drive.eep[(1, 4)]
    window = FileWindow(multi, "other.json", {"eep": Snapshot("eep", {"01-04": old + 1})})
    window.write_all()
    multi.stop_gen += 1  # the emergency stop, while the worker reads the EEP for the backup
    _until(multi, lambda: window.status.cget("text") == "未寫入")
    _pump(multi, 0.3)
    assert not asked and drive.eep[(1, 4)] == old
    window.destroy()


def test_minimaster_count_refresh_keeps_the_last_read_reply(app):
    _connect(app)
    win = app.minimaster
    win.show()
    completed = []
    win.send_frame(
        "606#4001100000000000", then=lambda error: completed.append((error, win.status.cget("text")))
    )
    _until(app, lambda: completed)
    error, reply = completed[0]
    assert error is None and "回覆" in reply
    win.after_cancel(win._job)
    win._drain()
    assert win.status.cget("text") == reply
    assert "已記錄" in win.log.counter.cget("text")
    win._close()
    _until(app, lambda: not win.log.counter.cget("text"))
