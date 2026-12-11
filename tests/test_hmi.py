"""HMI logic without hardware: status mapping, the python-can transport, and a window smoke test on mock."""

import re
import threading
import time
import tkinter
from types import SimpleNamespace

import pytest

from dexmart import multidrive, sdo
from dexmart.cia402 import decode_state
from dexmart.errors import (
    ConfigError,
    SafetyError,
    SdoAbortError,
    SdoTimeoutError,
    StaleStateError,
    TransportError,
)
from dexmart.frame import Frame
from dexmart.motor import NET_IO_X
from dexmart.pdo import default_cob_id
from dexmart_hmi import worker
from dexmart_hmi.minimaster import Holder, ListState, RunKind

FWD = 1


def test_status_mapping_follows_a_hmi():
    assert worker.classify(None) == worker.FINE
    assert worker.classify(SdoTimeoutError("t")) == worker.TIME_OUT
    assert worker.classify(SdoAbortError(6, 0x3001, 1, 0x06090030, "value")) == worker.CMD_DENY
    assert worker.classify(TransportError("x")) == worker.LINK_ERROR
    assert worker.classify(ConfigError("x")) == worker.REFUSED


def test_velocity_cap_refusals_are_explained_in_chinese(rig):
    """Codex 2026-12-04: a caller-cap overrun and a CSP step refusal fell back to the generic refusal text."""
    from dexmart import cia402

    _controller, motor, drive = rig
    drive.ram[(1, 11)] = 5
    c = motor.cia402()
    c.prepare()
    c.set_velocity_limit(100)
    c.set_mode(cia402.CSP, confirm=True)
    c.enable_operation(confirm=True)
    cases = [
        (lambda: c.set_profile(velocity=101, confirm=True), "速度超過設定的速度上限"),
        (lambda: c.set_position(c.csp_target + 10**6, confirm=True), "CSP 目標位置與上一個目標相差太多"),
    ]
    for call, text in cases:
        with pytest.raises(SafetyError) as refused:
            call()
        assert worker.describe(refused.value).startswith(text)
    c.disable_voltage()


class FakeBus:
    def __init__(self, incoming):
        self.incoming = list(incoming)
        self.sent = []
        self.shut = 0

    def send(self, msg, timeout=None):
        self.sent.append(msg)

    def recv(self, timeout):
        return self.incoming.pop(0) if self.incoming else None

    def shutdown(self):
        self.shut += 1


def test_pycan_transport_passes_classic_frames_only():
    can = pytest.importorskip("can")
    from dexmart.transport.pycan import PyCanTransport

    good = can.Message(arbitration_id=0x586, data=b"\x4b\x41\x60\x00\x40\x02\x00\x00", is_extended_id=False)
    ext = can.Message(arbitration_id=0x18FF0000, data=b"\x01", is_extended_id=True)
    bus = FakeBus([ext, good])
    t = PyCanTransport(bus=bus)
    t.send(Frame(0x606, b"\x40\x41\x60\x00\x00\x00\x00\x00"))
    assert bus.sent[0].arbitration_id == 0x606 and not bus.sent[0].is_extended_id
    assert t.recv(0.1) is None  # extended frame dropped
    assert t.recv(0.1) == Frame(0x586, bytes(good.data))
    t.close()
    t.close()
    assert bus.shut == 1


def test_mit_streamer_stops_on_refusal():
    calls = []

    def send_mit(*target):
        calls.append(target)
        if len(calls) == 3:
            raise ConfigError("refused")

    s = worker.MitStreamer(SimpleNamespace(send_mit=send_mit), rate_hz=500)
    s.set_target(1, 0, 5, 0.5, 0)
    s.start()
    time.sleep(0.1)
    assert not s.running and isinstance(s.error, ConfigError) and calls[0] == (1.0, 0.0, 5.0, 0.5, 0.0)


def _gate_mit_start(monkeypatch):
    """Hold every MitStreamer thread inside Thread.start() until proceed is set: the window in which the
    streamer already has its thread object but the thread has not started (a stop from the Tk thread lands
    there when the worker's Enable job is starting the stream)."""
    entered, proceed = threading.Event(), threading.Event()

    class Gated(threading.Thread):
        def start(self):
            entered.set()
            proceed.wait(5)
            super().start()

    class Threading:
        Thread = Gated

        def __getattr__(self, name):
            return getattr(threading, name)

    monkeypatch.setattr(worker, "threading", Threading())
    return entered, proceed


def _fd_count(drive):
    from dexmart.mit import EXIT_MOTOR_MODE

    return sum(f == EXIT_MOTOR_MODE for f in drive.mit_frames)


def test_mit_streamer_stop_before_its_thread_starts_sends_nothing(monkeypatch):
    calls = []
    entered, proceed = _gate_mit_start(monkeypatch)
    s = worker.MitStreamer(SimpleNamespace(send_mit=lambda *a: calls.append(a)), rate_hz=500)
    starter = threading.Thread(target=s.start)
    starter.start()
    try:
        assert entered.wait(5)
        s.stop()
    finally:
        proceed.set()
    starter.join(5)
    time.sleep(0.05)
    assert calls == [] and s.sent == 0 and not s.running


@pytest.fixture
def app(tmp_path, monkeypatch):
    tk = pytest.importorskip("tkinter")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))  # never read or write the user's saved settings
    # the CiA 402 log (hmi_cia402.csv) goes to tmp_path too
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.setenv("XMODIFIERS", "@im=none")  # same as hmi_linux.sh: Tk with ibus XIM is very slow
    from dexmart_hmi.app import App

    # The tests pump Tk with update(), not mainloop(). tkinter then makes a call from another thread wait a
    # second before it gives up, and Variable.__del__ is such a call when the worker thread frees a window's
    # variables (language rebuild). Under mainloop() the call returns at once. Seen as CI failures on 3.13.
    free_variable = tk.Variable.__del__

    def free_on_the_tk_thread_only(variable):
        if threading.current_thread() is threading.main_thread():
            free_variable(variable)

    monkeypatch.setattr(tk.Variable, "__del__", free_on_the_tk_thread_only)

    settings = {
        "backend": "mock",
        "channel": "can0",
        "bitrate": 1000000,
        "nodes": "6",
        "current": None,
        "sdo_timeout": 0.5,
    }
    try:
        window = App(settings)
    except tk.TclError:
        pytest.skip("no display")
    window.withdraw()
    from dexmart_hmi import theme

    show = theme._show_dialog
    monkeypatch.setattr(
        theme, "_show_dialog", lambda *a, **k: "ok" if a[2:] == ("info", "ok") else show(*a, **k)
    )
    import sys

    hooks = sys.excepthook, threading.excepthook
    yield window
    window._quit()
    from dexmart_hmi import log

    log.setup(None)
    sys.excepthook, threading.excepthook = hooks
    import gc

    gc.collect()  # free this App's cycles now; the MIT watchdog test flaked without it (GC cause inferred)


def _pump(window, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        window.update()
        time.sleep(0.01)


def _until(window, cond, timeout=10.0):
    """Pump Tk until cond() is true; fails with a message instead of relying on a fixed sleep."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        window.update()
        if cond():
            return
        time.sleep(0.01)
    raise AssertionError(f"condition not met within {timeout}s (worker queue: {window.worker._jobs.qsize()})")


def _connect(window):
    window.connect()
    _until(window, lambda: window.motor is not None, 10.0)


def test_window_connects_to_mock_and_reads_parameters(app):
    _connect(app)
    assert app.motor is not None and "OMS2MD1V100b" in app.conn_text.cget("text")
    params = app.pages["params"]
    _until(app, lambda: params.values.get("ram", {}).get("01-11") == 6, 10.0)
    assert str(params.tree.set("01-11", "ram")) == "6"
    _drive(app).ram[(9, 25)] = 1234  # changed outside the window: the page picks it up by itself
    params.interval.set(1)
    _until(app, lambda: str(params.tree.set("09-25", "ram")) == "1234", 10.0)
    monitor = app.pages["monitor"]
    assert monitor.tree.exists("Data01")  # updates start by themselves after connect
    assert monitor.tree.set("Data01", "addr") == "4600h"
    monitor.tree.selection_set("Data01")
    monitor._open_chart(None)
    _until(app, lambda: len(monitor.charts["Data01"].data) >= 2)  # still updating
    assert params.tree.exists("g1") and "Motor" in str(params.tree.set("g1", "name"))
    diag = app.pages["diag"]
    assert diag.tree.get_children()
    mit = app.mit.page
    app.run(app.motor.prepare)
    _pump(app, 1.0)
    app.emergency_stop()
    assert not mit.streamer or not mit.streamer.running
    app.disconnect()
    _pump(app, 1.0)
    assert app.motor is None and app.status_label.cget("text") == "連接埠未開啟"


def test_monitor_section_box_lists_the_file_sections(app):
    _connect(app)
    monitor = app.pages["monitor"]
    driver = app.motor.driver
    assert tuple(monitor.user_box.cget("values")) == ("User", "Engineer") and monitor.user_box.get() == "User"
    monitor.user_box.set("Engineer")
    monitor._source_changed()
    assert list(monitor.items) == [i.key for i in driver.monitor_engineer]
    seen = []
    app.motor.read_monitor = lambda keys=None, group="User": seen.append(group) or {}
    monitor._reader()()
    assert seen == ["Engineer"]


def test_a_monitor_section_the_firmware_lacks_over_can_shows_one_message_row(app):
    _connect(app)
    monitor = app.pages["monitor"]
    _until(app, lambda: not monitor._pending)
    for sub in range(1, 33):
        _drive(app).od.pop((0x3049, sub), None)  # OMS2 V0100 aborts 3049h over CAN (bench 2026-10-05)
    monitor.user_box.set("Engineer")
    monitor._source_changed()
    monitor.refresh()
    _until(app, lambda: not monitor._pending and monitor.tree.exists("not-provided"))
    assert monitor.tree.get_children() == ("not-provided",)
    assert "UART" in monitor.tree.set("not-provided", "name")
    assert monitor._backoff == 5  # polled at the slowest rate while the drive keeps refusing
    monitor.user_box.set("User")
    monitor._source_changed()
    assert monitor._backoff == 0
    _until(app, lambda: monitor.tree.exists("Data01"), 2.0)  # read now, not after the 8 s backoff tick


def test_the_not_provided_row_gives_way_to_question_marks_on_a_link_fault(app, monkeypatch):
    _connect(app)
    monitor = app.pages["monitor"]
    _until(app, lambda: not monitor._pending)
    monitor.hold.set(True)
    for sub in range(1, 33):
        _drive(app).od.pop((0x3049, sub), None)
    monitor.user_box.set("Engineer")
    monitor._source_changed()
    monitor.refresh()
    _until(app, lambda: not monitor._pending and monitor.tree.exists("not-provided"))
    monitor._open_chart(None)
    monitor.tree.selection_set("not-provided")
    monitor._open_chart(None)
    assert not monitor.charts
    _fail_reads(app, monkeypatch, "read_monitor")
    monitor.refresh()
    _until(app, lambda: not monitor._pending and not monitor.tree.exists("not-provided"))
    assert set(_values(monitor, "value").values()) == {"？"}


def test_parse_nodes():
    from dexmart_hmi.app import parse_nodes

    assert parse_nodes("6") == [6]
    assert parse_nodes(" 1-3, 6,2 ") == [1, 2, 3, 6]
    for bad in ("", "0", "128", "3-1", "a"):
        with pytest.raises(ValueError):
            parse_nodes(bad)


@pytest.fixture
def multi(app, monkeypatch):
    """The app set to nodes 6, 7, 8 where node 8 never answers."""
    from dexmart import MockDrive
    from dexmart_hmi import app as app_mod

    monkeypatch.setattr(app_mod, "_mock_drives", lambda nodes: [MockDrive(n) for n in nodes if n != 8])
    app.settings["nodes"] = "6-8"
    _connect(app)
    return app


def test_connect_marks_a_silent_node_offline(multi):
    assert multi.online == {6, 7} and multi.motor.node == 6
    assert set(multi.controller.motors) == {6, 7, 8}
    assert "Node 6" in multi.conn_text.cget("text")


def test_select_axis_moves_every_page_to_the_new_motor(multi, monkeypatch):
    monkeypatch.setattr("tkinter.messagebox.showwarning", lambda *a, **k: None)
    multi.select_axis(7)
    _pump(multi, 1.0)
    assert multi.motor.node == 7 and multi.pages["params"].motor is multi.motor
    assert multi.mit.page.motor is multi.motor and "Node 7" in multi.conn_text.cget("text")
    assert multi.settings["current"] == 7
    multi.select_axis(8)  # offline: refused
    _pump(multi, 0.3)
    assert multi.motor.node == 7


def test_select_axis_is_refused_while_mit_streams(multi, monkeypatch):
    monkeypatch.setattr(multi, "confirm", lambda *a, **k: True)
    monkeypatch.setattr("tkinter.messagebox.showwarning", lambda *a, **k: None)
    mit = multi.mit.page
    multi.run(multi.motor.prepare)
    mit.enable()
    _pump(multi, 1.0)
    assert mit.active()
    multi.select_axis(7)
    _pump(multi, 0.3)
    assert multi.motor.node == 6 and mit.active()
    multi.emergency_stop()


def test_scan_finds_the_answering_nodes(app, monkeypatch):
    from dexmart import MockDrive
    from dexmart_hmi import app as app_mod

    monkeypatch.setattr(app_mod, "_mock_drives", lambda nodes: [MockDrive(3), MockDrive(6)])
    assert app_mod.scan_nodes(dict(app.settings)) == [3, 6]


def test_scan_finds_nodes_above_15_and_counts_an_abort(app, monkeypatch):
    from dexmart import MockDrive
    from dexmart_hmi import app as app_mod

    no_1001 = MockDrive(20)
    del no_1001.od[(0x1001, 0)]  # answers abort 06020000: the node is there
    monkeypatch.setattr(app_mod, "_mock_drives", lambda nodes: [MockDrive(6), no_1001])
    assert app_mod.scan_nodes(dict(app.settings)) == [6, 20]


def _drive(app):
    return next(iter(app.controller.transport.drives.values()))


def test_emergency_stop_cancels_a_queued_enable(app, monkeypatch):
    monkeypatch.setattr(app, "confirm", lambda *a, **k: True)
    _connect(app)
    mit = app.mit.page
    app.worker.submit(lambda: time.sleep(0.5))  # a slow job ahead of the Enable
    mit.enable()
    app.emergency_stop()
    _pump(app, 1.5)
    assert not _drive(app).enabled and not mit.active()
    assert not [t for t in __import__("threading").enumerate() if t.name == "hmi-mit"]


def test_second_enable_and_stream_toggle_leave_no_orphan_streamer(app, monkeypatch):
    import threading

    monkeypatch.setattr(app, "confirm", lambda *a, **k: True)
    _connect(app)
    mit = app.mit.page
    app.run(app.motor.prepare)
    app.worker.submit(lambda: time.sleep(0.3))
    mit.enable()
    mit.enable()  # refused while the first is pending
    mit.toggle_stream()  # refused while Enable is pending
    _until(app, lambda: mit.streamer.running and _drive(app).enabled)
    mit.stop_stream()
    _until(app, lambda: not [t for t in threading.enumerate() if t.name == "hmi-mit"])
    _until(app, lambda: app.motor.watchdog_tripped and not _drive(app).enabled)  # the watchdog sent FD


def test_every_interface_string_has_simplified_and_english():
    import ast
    import re
    from pathlib import Path

    from dexmart_hmi.strings import TABLE

    src = Path(__file__).resolve().parents[1] / "src" / "dexmart_hmi"
    missing = []
    for path in sorted(p for p in src.glob("*.py") if p.name != "strings.py"):
        for m in re.finditer(r'\bT\(\s*((?:"(?:[^"\\]|\\.)*"\s*)+)', path.read_text(encoding="utf-8")):
            text = "".join(ast.literal_eval(p) for p in re.findall(r'"(?:[^"\\]|\\.)*"', m.group(1)))
            if text not in TABLE:
                missing.append(text)
    from dexmart_hmi.pages import CIA402_MODES, MitPage

    for mode in CIA402_MODES:  # texts that reach T() through a variable
        missing += [text for text in (mode[2], mode[3], mode[4]) if text not in TABLE]
    missing += [label for _key, label, *_ in MitPage.FIELDS if label not in TABLE and not label.isascii()]
    assert missing == []
    assert all(isinstance(row, str) and row for row in TABLE.values())


def test_about_box_points_to_the_third_party_notices_in_both_languages(app, monkeypatch):
    infos = []
    monkeypatch.setattr("tkinter.messagebox.showinfo", lambda title, text, **k: infos.append(text))
    app.show_about()
    app.set_language("en")
    _pump(app, 1.0)
    app.show_about()
    app.set_language("zh_TW")
    _pump(app, 1.0)
    assert len(infos) == 2 and all("THIRD-PARTY-NOTICES.txt" in text for text in infos)
    assert "第三方開放原始碼元件" in infos[0] and "third-party open-source components" in infos[1]


def test_language_switch_keeps_the_net_io_immediate_send_choice(app):
    app.netio.page.instant.set(False)
    app.set_language("en")
    _pump(app, 1.0)
    assert not app.netio.page.instant.get()
    app.set_language("zh_TW")
    _pump(app, 1.0)
    assert not app.netio.page.instant.get()


def test_language_switch_rebuilds_and_keeps_the_connection(app):
    _connect(app)
    app.set_language("en")
    _pump(app, 2.0)
    assert app.notebook.tab(0, "text") == "Parameters" and app.motor is not None
    menubar = app.nametowidget(app["menu"])  # relabelled in place, never replaced
    assert menubar.entrycget(0, "label") == "File" and menubar.entrycget(5, "label") == "Help"
    app._note_until = 0.0  # a note from the rebuild holds for NOTE_HOLD; the next good poll then replaces it
    _until(app, lambda: app.status_label.cget("text") == "Connected")
    assert app.pages["params"].tree.exists("01-11")
    row = " ".join(str(v) for v in app.pages["params"].tree.item("02-01", "values"))
    assert "Upper Limit" in row and row.isascii()  # parameter texts follow the language
    app.set_language("zh_CN")  # dropped 2026-11-17: an old settings.json value falls back to Chinese
    _pump(app, 1.0)
    assert app.notebook.tab(1, "text") == "監視資料"
    assert "調速上限" in " ".join(str(v) for v in app.pages["params"].tree.item("02-01", "values"))
    app.set_language("zh_TW")


def test_tk_variables_freed_on_the_worker_thread_do_not_stall_it(app):
    import tkinter as tk

    held = [tk.StringVar(app) for _ in range(3)]

    def free():
        start = time.monotonic()
        held.clear()
        return time.monotonic() - start

    took = []
    app.worker.submit(free, took.append, took.append)
    _until(app, lambda: took, 30)
    assert took[0] < 0.5


def test_keypad_opens_from_diagnosis_and_writes_ram(app):
    import tkinter as tk

    from dexmart_hmi.pages import CalcDialog

    _connect(app)
    errors = []
    app.report_callback_exception = lambda *exc: errors.append(exc)
    app.pages["params"].edit("09-17")  # what a double-click on 「參數 09-17」 in 診斷 calls
    _pump(app, 0.5)
    dialogs = [w for w in app.winfo_children() if isinstance(w, CalcDialog)]
    assert len(dialogs) == 1 and not errors
    d = dialogs[0]
    d.target.set("ram")
    for key in "2":
        d._key(key)
    d._ok()
    # The write queues behind the pages' polling reads (2 x 288 parameters per params tick); on a loaded
    # machine those take seconds each and the queue never empties, so wait long instead of waiting for idle.
    _until(app, lambda: _drive(app).ram[(9, 17)] == 2, 30.0)
    assert not [w for w in app.winfo_children() if isinstance(w, tk.Toplevel) and isinstance(w, CalcDialog)]
    again = CalcDialog(
        app, "09-17", {"eep": 0, "ram": 2}
    )  # the next dialog starts at the target last written
    assert (
        again.target.get() == "ram" and again.display.get() == "2"
    )  # bench 2026-11-16: RAM writes went to EEP
    again.destroy()


def test_language_switch_with_a_monitor_read_in_flight_keeps_the_worker_alive(app):
    _connect(app)
    old = app.pages["monitor"]
    app.worker.submit(lambda: time.sleep(0.3), None, None)  # hold the worker so the read is still queued
    old._pending = False
    old.refresh()
    app.set_language("en")
    _pump(app, 2.0)
    done = []
    app.worker.submit(lambda: 1, done.append, done.append)
    _until(app, lambda: done == [1])
    assert app.pages["monitor"] is not old
    # the new page polls on its own: _pending is true while one of its reads is out, so wait for it to clear
    # instead of looking once (failed twice in full runs under load, 2026-11-16; never alone)
    _until(app, lambda: not app.pages["monitor"]._pending)


def test_overview_polls_round_robin_and_retries_offline(multi):
    from dexmart import MockDrive

    multi.open_overview()
    ov = multi.overview
    multi.retry_s = 0.5
    _pump(multi, 2.0)
    assert ov.tree.set("6", "online") == "在線" and ov.tree.set("8", "online") == "離線"
    assert ov.tree.set("6", "d01") != "" and ov.tree.set("7", "d01") != ""
    multi.controller.transport.drives[8] = MockDrive(8)  # node 8 powers up
    _pump(multi, 2.5)
    assert 8 in multi.online and ov.tree.set("8", "online") == "在線"


def test_axis_monitor_windows_are_independent_of_the_current_axis(multi):
    multi.open_axis_monitor(7)
    multi.open_axis_monitor(7)  # second open only raises the window
    _pump(multi, 1.5)
    assert list(multi.axis_windows) == [7]
    w = multi.axis_windows[7]
    assert w.page.motor.node == 7 and w.page.tree.exists("Data01")
    multi.select_axis(6)
    assert w.page.motor.node == 7
    assert [str(c.cget("value")) for c in w.page.source_buttons] == ["dynamic", "monitor", "history"]
    multi.disconnect()
    _pump(multi, 0.5)
    assert multi.axis_windows == {} and multi.overview is None


def test_axis_monitor_window_offers_dynamic_and_polls_the_same_objects_as_the_main_tab(multi, monkeypatch):
    asked = []
    monkeypatch.setattr(multi, "confirm", lambda *a, **k: asked.append(a) or True)
    multi.open_axis_monitor(7)
    page = multi.axis_windows[7].page
    main = multi.pages["monitor"]
    assert page.page_box.cget("values") == main.page_box.cget("values")
    assert page.page_box.winfo_manager() == "grid"
    page.kind.set("dynamic")
    page._source_changed()
    assert len(asked) == 1 and page._dynamic_ok  # the same RAM 09-17 confirm as the main tab
    assert list(page.items) == [i.key for i in page.motor.driver.dynamic[0]]
    first = next(iter(page.items))
    _until(
        multi, lambda: (page.refresh(), page.tree.exists(first) and page.tree.set(first, "value") != "？")[1]
    )
    assert page.motor.node == 7 and multi.motor.node == 6


def test_two_views_of_one_node_follow_the_dynamic_page_either_one_sets(multi, monkeypatch):
    from dexmart_hmi import theme

    monkeypatch.setattr(multi, "confirm", lambda *a, **k: True)
    multi.select_axis(7)
    multi.open_axis_monitor(7)
    detached, main = multi.axis_windows[7].page, multi.pages["monitor"]
    detached.kind.set("dynamic")
    detached._source_changed()
    detached.page.set("Page1")
    detached._source_changed()
    assert multi.controller.motors[7].dynamic_page == 1 and main.page.get() == "Page1"
    multi.controller.motors[7].dynamic_page = 2
    theme.follow_dynamic_page(multi, multi.controller.motors[7])
    assert main.page.get() == "Page2" and detached.page.get() == "Page2"


def test_emergency_stop_sends_fd_to_every_motor(multi, monkeypatch):
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda *a, **k: None)
    drives = multi.controller.transport.drives
    for n in (6, 7):
        m = multi.controller.motors[n]
        m.set_watchdog(None)  # otherwise the watchdog FD would stop node 7 by itself
        multi.run(m.prepare)
        multi.run(m.enable)
    _pump(multi, 1.0)
    assert drives[6].enabled and drives[7].enabled

    def broken():
        raise OSError("x")

    monkeypatch.setattr(multi.controller.motors[6], "disable", broken)
    multi.emergency_stop()
    _pump(multi, 0.5)
    assert not drives[7].enabled


def test_net_io_follows_the_axis_switch_and_names_the_node(multi, monkeypatch):
    drives = multi.controller.transport.drives
    drives[6].od[(0x3014, 0)] = 0b1000  # X3 on node 6 only
    multi.netio.show()
    page = multi.netio.page
    _until(multi, lambda: page.x_vars[3].get())
    multi.select_axis(7)
    _until(multi, lambda: page._read_node == 7)
    assert not page.x_vars[3].get()  # node 7's word, not node 6's
    page.write()
    _until(multi, lambda: not page._sending)
    assert drives[7].od[(0x3014, 0)] == 0 and drives[6].od[(0x3014, 0)] == 0b1000


def test_file_window_refuses_to_write_after_an_axis_switch(multi, monkeypatch):
    from dexmart_hmi.pages import FileWindow

    warned = []
    monkeypatch.setattr("tkinter.messagebox.showwarning", lambda *a, **k: warned.append(a))
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda *a, **k: True)
    snap = multi.motor.read_all("eep")
    window = FileWindow(multi, "test.json", {"eep": snap})
    assert "Node 6" in window.title()
    multi.select_axis(7)
    before = dict(multi.controller.transport.drives[7].eep)
    window.write_all()
    _pump(multi, 1.0)
    assert warned and multi.controller.transport.drives[7].eep == before
    window.destroy()


def test_file_window_write_all_keeps_the_node_id(multi, monkeypatch):
    from dexmart_hmi.pages import FileWindow

    asked = []
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda title, text, **k: asked.append(text) or True)
    monkeypatch.setattr("tkinter.messagebox.showinfo", lambda *a, **k: None)
    errors = []
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda title, text, **k: errors.append(text))
    from dexmart.snapshot import Snapshot

    snap = Snapshot("eep", {"01-04": 4000, "09-19": 6})  # taken from node 6, written to node 7
    multi.select_axis(7)
    window = FileWindow(multi, "test.json", {"eep": snap})
    window.write_all()
    drive = multi.controller.transport.drives[7]
    _until(multi, lambda: drive.eep[(1, 4)] == 4000 or errors)
    assert not errors and drive.eep[(9, 19)] == 7 and "09-19" in asked[0]
    window.destroy()


def test_file_window_write_all_skips_rows_outside_the_drive_range(multi, monkeypatch):
    from dexmart.snapshot import Snapshot
    from dexmart_hmi.pages import FileWindow

    asked, errors, infos = [], [], []
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda title, text, **k: asked.append(text) or True)
    monkeypatch.setattr("tkinter.messagebox.showinfo", lambda title, text, **k: infos.append(text))
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda title, text, **k: errors.append(text))
    drive = multi.controller.transport.drives[6]
    assert drive.max[(7, 23)] == 0 and drive.eep[(7, 23)] == 0
    window = FileWindow(multi, "106.PELB", {"eep": Snapshot("eep", {"01-04": 4000, "07-23": 32, "07-24": 0})})
    window.write_all()
    _until(multi, lambda: infos or errors)
    assert not errors and len(asked) == 1
    assert "07-23" in asked[0] and "0..0" in asked[0]
    assert drive.eep[(1, 4)] == 4000 and drive.eep[(7, 23)] == 0
    assert "失敗" not in window.status.cget("text")
    window.destroy()


def test_file_window_writes_the_a_hmi_106_pelb_without_its_mit_ranges(multi, monkeypatch):
    from pathlib import Path

    from dexmart.snapshot import load_pelb
    from dexmart_hmi.pages import FileWindow

    asked, errors, infos = [], [], []
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda title, text, **k: asked.append(text) or True)
    monkeypatch.setattr("tkinter.messagebox.showinfo", lambda title, text, **k: infos.append(text))
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda title, text, **k: errors.append(text))
    drive = multi.controller.transport.drives[6]
    path = Path(__file__).parent / "data" / "106.PELB"
    window = FileWindow(multi, str(path), load_pelb(path))
    window.write_all()
    _until(multi, lambda: infos or errors, timeout=10)
    assert not errors and len(asked) == 1
    assert "07-23" in asked[0] and "07-25" in asked[0]
    assert (drive.eep[(7, 23)], drive.eep[(7, 25)]) == (0, 0)
    assert "失敗" not in window.status.cget("text")
    window.destroy()


def test_file_window_write_all_with_only_a_refused_difference_writes_nothing(multi, monkeypatch):
    from dexmart.snapshot import Snapshot
    from dexmart_hmi.pages import FileWindow

    asked, errors, infos = [], [], []
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda title, text, **k: asked.append(text) or True)
    monkeypatch.setattr("tkinter.messagebox.showinfo", lambda title, text, **k: infos.append(text))
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda title, text, **k: errors.append(text))
    drive = multi.controller.transport.drives[6]
    before = dict(drive.eep)
    window = FileWindow(
        multi, "106.PELB", {"eep": Snapshot("eep", {"01-04": drive.eep[(1, 4)], "07-23": 32})}
    )
    window.write_all()
    _until(multi, lambda: infos or errors)
    assert not errors and not asked and drive.eep == before
    assert "07-23" in infos[0] and "0..0" in infos[0]
    window.destroy()


def test_file_window_write_all_names_every_refused_row(multi, monkeypatch):
    """More refused rows than the box gives reasons for: each id is still named before the operator confirms."""
    from dexmart.errors import ConfigError
    from dexmart.snapshot import Snapshot
    from dexmart_hmi.pages import FileWindow

    asked = []
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda title, text, **k: asked.append(text) or False)
    drive, motor = multi.controller.transport.drives[6], multi.controller.motors[6]
    refused = [f"02-{n:02d}" for n in range(1, 12)]
    file = {pid: drive.eep[(2, int(pid[3:]))] + 1 for pid in refused} | {"01-04": drive.eep[(1, 4)] + 1}
    monkeypatch.setattr(
        motor, "check_many", lambda values, target: {pid: ConfigError("no") for pid in refused}
    )
    window = FileWindow(multi, "other.json", {"eep": Snapshot("eep", file)})
    window.write_all()
    _until(multi, lambda: asked)
    assert all(pid in asked[0] for pid in refused)
    window.destroy()


def test_file_window_write_all_with_nothing_left_still_says_the_node_id_is_kept(multi, monkeypatch):
    from dexmart.snapshot import Snapshot
    from dexmart_hmi.pages import FileWindow

    infos = []
    monkeypatch.setattr("tkinter.messagebox.showinfo", lambda title, text, **k: infos.append(text))
    drive = multi.controller.transport.drives[6]
    window = FileWindow(
        multi, "other.json", {"eep": Snapshot("eep", {"01-04": drive.eep[(1, 4)], "07-23": 32, "09-19": 3})}
    )
    window.write_all()
    _until(multi, lambda: infos)
    assert "07-23" in infos[0] and "09-19" in infos[0]
    window.destroy()


def test_emergency_stop_unblocks_overview_polling(multi):
    multi.open_overview()
    ov = multi.overview
    multi.worker.submit(lambda: time.sleep(0.5))  # the overview's read queues behind this and gets dropped
    ov._tick()
    assert multi._probing
    multi.emergency_stop()
    _until(multi, lambda: not multi._probing)


def test_emergency_stop_delivers_cancellations_to_queued_page_reads(multi, monkeypatch):
    errors = []
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda *a, **k: errors.append(a))
    params, diag = multi.pages["params"], multi.pages["diag"]
    _until(multi, lambda: not params._pending and not diag._pending)
    multi.worker.submit(lambda: time.sleep(0.5))
    params.read_all()
    diag.refresh()
    assert params._pending and diag._pending
    multi.emergency_stop()
    _until(multi, lambda: not params._pending and not diag._pending)
    assert errors == []  # a dropped job is not an error the operator has to dismiss


def test_emergency_stop_during_connect_resets_the_connect_button(app, monkeypatch):
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda *a, **k: None)
    app.worker.submit(lambda: time.sleep(0.5))
    app.connect()
    assert app._connecting
    app.emergency_stop()
    _until(app, lambda: not app._connecting)
    assert str(app.btn_connect.cget("state")) == "normal" and app.controller is None


def test_disconnect_close_survives_an_emergency_stop(multi):
    controller = multi.controller
    multi.worker.submit(lambda: time.sleep(0.5))
    multi.disconnect()
    multi.emergency_stop()  # Esc right after Disconnect: the close job must not be dropped
    _until(multi, lambda: controller.transport.closed)


def test_dynamic_confirmation_is_asked_again_on_another_axis(multi):
    monitor = multi.pages["monitor"]
    monitor._dynamic_ok = True  # confirmed on node 6
    multi.select_axis(7)
    assert not monitor._dynamic_ok  # node 7's RAM 09-17 is not written without asking


def test_overview_marks_a_node_offline_when_it_stops_answering(multi):
    multi.open_overview()
    _pump(multi, 1.5)
    assert 7 in multi.online
    del multi.controller.transport.drives[7]  # node 7 loses power
    # a dead read takes 3 SDO attempts (upload_retries = 2), so the mark comes after about 3 sdo_timeouts
    _until(multi, lambda: 7 not in multi.online and multi.overview.tree.set("7", "online") == "離線")


def test_nodes_are_watched_without_the_overview_and_another_axis_does_not_change_the_link_status(multi):
    from dexmart import MockDrive
    from dexmart_hmi.worker import FINE

    multi.WATCH_MS, multi.retry_s = 100, 0.5
    multi._watch()  # the timer started at the 2 s of the class
    drives = multi.controller.transport.drives
    old = drives.pop(7)  # node 7 loses power; the overview is closed (bench 2026-11-16: it stayed online)
    _until(multi, lambda: 7 not in multi.online, 15)
    assert multi._link_logged == FINE and "Node 7" in multi.status_label.cget("text")  # axis 6 is fine
    drives[7] = old
    drives[8] = MockDrive(8)  # silent at connect, powered now
    _until(multi, lambda: multi.online == {6, 7, 8}, 15)


def test_nodes_are_not_watched_while_a_window_controls_an_axis(multi, monkeypatch):
    multi.WATCH_MS = 100
    monkeypatch.setattr(
        multi, "control_holder", lambda m=None, own=True: Holder.MIT
    )  # the stop buttons share the worker
    multi._watch()  # the timer started at the 2 s of the class: without this the guard is hardly exercised
    del multi.controller.transport.drives[7]
    _pump(multi, 5.0)
    assert 7 in multi.online


def test_offline_retry_does_a_real_read_not_the_cached_identity(multi):
    multi.open_overview()
    multi.retry_s = 0.5
    _pump(multi, 1.5)
    del multi.controller.transport.drives[7]  # node 7 (identity cached) loses power
    _pump(multi, 6.0)  # detection takes about 3 sdo_timeouts; the offline retries after it keep it offline
    assert 7 not in multi.online  # bench 2026-10-07: the cached identity made a dead node look online


def test_toolbar_has_no_hover_tip(app):
    assert not hasattr(app, "_tip")  # user 2026-10-07: no tooltip box next to the right-hand buttons


def _net_io(multi, ram=None, x=0, shown=True):
    """shown=False: the page read the drive, the window is closed again (Mini-Master refuses beside it)."""
    drive = multi.controller.transport.drives[6]
    for (g, i), v in (ram or {}).items():
        drive.ram[(g, i)] = v
    drive.od[(0x3014, 0)] = x
    multi.netio.show()
    _pump(multi, 1.0)
    if not shown:
        multi.netio.withdraw()
    return multi.netio.page, drive


def test_net_io_names_each_x_function_and_marks_motion(multi):
    page, _ = _net_io(multi, {(9, 1): 1, (9, 3): 14, (9, 4): 8})  # X0 FWD, X2 SERVO-ON, X3 ALM-RST
    assert page.visible_bits == [0, 2, 3]  # user 2026-10-07: only assigned functions, NC rows hidden
    assert "FWD" in page.functions[0].get() and "SERVO-ON" in page.functions[2].get()
    assert "ALM-RST" in page.functions[3].get() and not page.functions[0].get()[0].isdigit()
    assert page.motion_bits == {0, 2} and not hasattr(page, "y_vars")
    assert [page._rows[b][2].cget("text") for b in page.visible_bits] == ["X0", "X2", "X3"]  # user 2026-11-17
    assert "12" in page.note.cget("text")  # the 12 unassigned inputs are named, not listed


def test_net_io_send_goes_out_without_a_confirm_box(multi, monkeypatch):
    def no_box(*a, **k):
        raise AssertionError("送出訊號 opened a confirm box")

    monkeypatch.setattr(multi, "confirm", no_box)
    page, drive = _net_io(multi, {(9, 1): 1, (9, 4): 8})  # X0 FWD, X3 ALM-RST
    page.x_vars[0].set(True)
    page.write()
    _until(multi, lambda: drive.od[(0x3014, 0)] == 1 and page._drive_x == 1)
    assert page.motion_on() and page.pending_bits() == set()


def test_net_io_click_sends_at_once_with_immediate_send_ticked_by_default(multi, monkeypatch):
    def no_box(*a, **k):
        raise AssertionError("an immediate send opened a confirm box")

    monkeypatch.setattr(multi, "confirm", no_box)
    page, drive = _net_io(multi, {(9, 1): FWD, (9, 4): ALM_RST})
    written = _net_io_writes(monkeypatch, page.motor)
    assert page.instant.get()
    page._rows[0][1].invoke()
    _until(multi, lambda: drive.od[(0x3014, 0)] == 1 and not page._sending and page._drive_x == 1)
    page._rows[3][3].event_generate("<Button-1>")
    _until(multi, lambda: drive.od[(0x3014, 0)] == 0b1001 and not page._sending and page._drive_x == 0b1001)
    page._rows[0][2].event_generate("<Button-1>")
    _until(multi, lambda: drive.od[(0x3014, 0)] == 0b1000 and not page._sending and page._drive_x == 0b1000)
    assert written == [1, 0b1001, 0b1000] and page.pending_bits() == set()


def test_net_io_reads_and_cleared_ticks_never_send(multi, monkeypatch):
    _quiet(monkeypatch, multi)
    page, drive = _net_io(multi, {(9, 1): FWD, (9, 4): ALM_RST}, x=1)
    written = _net_io_writes(monkeypatch, page.motor)
    page.refresh()
    _pump(multi, 0.5)
    page.clear_ticks()
    _pump(multi, 0.3)
    assert written == [] and drive.od[(0x3014, 0)] == 1 and page.pending_bits() == {0}


def test_net_io_click_without_immediate_send_waits_for_the_send_button(multi, monkeypatch):
    _quiet(monkeypatch, multi)
    page, drive = _net_io(multi, {(9, 1): FWD, (9, 4): ALM_RST})
    written = _net_io_writes(monkeypatch, page.motor)
    page.instant.set(False)
    page._rows[3][1].invoke()
    _pump(multi, 0.3)
    assert written == [] and page.pending_bits() == {3}
    page.instant.set(True)
    _pump(multi, 0.3)
    assert written == [] and page.pending_bits() == {3}
    page.write()
    _until(multi, lambda: drive.od[(0x3014, 0)] == 0b1000 and not page._sending)
    assert written == [0b1000]


def test_net_io_immediate_click_refusal_goes_to_the_status_bar_while_mit_streams(multi, monkeypatch):
    boxes = []
    monkeypatch.setattr("tkinter.messagebox.showwarning", lambda *a, **k: boxes.append(a))
    page, drive = _net_io(multi, {(9, 1): FWD, (9, 16): 1})
    monkeypatch.setattr(multi, "mit_active", lambda: True)
    page._rows[0][1].invoke()
    _pump(multi, 0.3)
    assert not boxes and "09-16" in multi.status_label.cget("text") and drive.od[(0x3014, 0)] == 0


def test_net_io_refusal_goes_to_the_status_bar_while_mit_streams(multi, monkeypatch):
    boxes = []
    monkeypatch.setattr("tkinter.messagebox.showwarning", lambda *a, **k: boxes.append(a))
    page, drive = _net_io(multi, {(9, 1): 1, (9, 16): 1})  # inverted 09-16: refused
    monkeypatch.setattr(multi, "mit_active", lambda: True)
    page.x_vars[0].set(True)
    page.write()
    _pump(multi, 0.3)
    assert not boxes and "09-16" in multi.status_label.cget("text") and drive.od[(0x3014, 0)] == 0


def test_net_io_marks_unwritten_changes_and_all_off_clears_x(multi, monkeypatch):
    page, drive = _net_io(multi, x=0b101)
    assert page.pending_bits() == set()
    page.x_vars[1].set(True)
    assert page.pending_bits() == {1}

    def no_box(*a, **k):
        raise AssertionError("全部取消 opened a confirm box")

    monkeypatch.setattr(multi, "confirm", no_box)
    page.all_off()
    assert not any(v.get() for v in page.x_vars)
    _until(multi, lambda: drive.od[(0x3014, 0)] == 0 and page._drive_x == 0)


def test_net_io_refuses_inverted_logic_from_09_16(multi, monkeypatch):
    warned = []
    monkeypatch.setattr("tkinter.messagebox.showwarning", lambda *a, **k: warned.append(a))
    monkeypatch.setattr(multi, "confirm", lambda *a, **k: True)
    page, drive = _net_io(multi, {(9, 1): 1, (9, 16): 1})  # X0 FWD with ON = 0: writing 0 would start it
    page.all_off()
    page.write()
    _pump(multi, 0.5)
    assert len(warned) == 1 and drive.od[(0x3014, 0)] == 0 and "09-16" in page.note.cget("text")


@pytest.mark.parametrize("logic", [pytest.param(0x0020, id="x5-nc-only"), pytest.param(0x0001, id="x0-fwd")])
def test_net_io_all_off_under_09_16_not_0_is_refused_and_leaves_the_stops_nothing_to_clear(
    multi, monkeypatch, logic
):
    """Reviewer 1faa610 #3: a refused 全部取消 must not leave a Net IO mark that no stop can ever clear."""
    monkeypatch.setattr("tkinter.messagebox.showwarning", lambda *a, **k: None)
    monkeypatch.setattr(multi, "confirm", lambda *a, **k: True)
    page, drive = _net_io(multi, {(9, 1): 1, (9, 16): logic}, x=1)
    m = page.motor
    sent = len(multi.controller.transport.sent)
    page.all_off()
    _pump(multi, 0.5)
    assert drive.od[(0x3014, 0)] == 1 and not m.net_io_on
    assert multi.controller.run_stops([m]) == {} and drive.od[(0x3014, 0)] == 1
    downloads = [
        f for f in multi.controller.transport.sent[sent:] if f.can_id == 0x606 and f.data[0] >> 5 == 1
    ]
    assert [f for f in downloads if f.data[1:3] == (0x3014).to_bytes(2, "little")] == []


@pytest.mark.parametrize(
    "logic", [pytest.param(0x0020, id="x5-nc"), pytest.param(0x8000, id="bit15-no-input")]
)
def test_net_io_refuses_any_09_16_bit_also_on_inputs_it_does_not_show(multi, monkeypatch, logic):
    warned = []
    monkeypatch.setattr("tkinter.messagebox.showwarning", lambda *a, **k: warned.append(a))
    page, drive = _net_io(multi, {(9, 1): 1, (9, 16): logic})
    page.x_vars[0].set(True)
    page.write()
    _pump(multi, 0.5)
    assert warned and drive.od[(0x3014, 0)] == 0 and "09-16" in page.note.cget("text")


def test_net_io_refuses_to_send_where_09_16_is_not_the_net_io_logic(multi, monkeypatch):
    from dataclasses import replace

    warned = []
    monkeypatch.setattr("tkinter.messagebox.showwarning", lambda *a, **k: warned.append(a))
    page, drive = _net_io(multi, {(9, 1): 1})
    m = page.motor
    monkeypatch.setitem(m.driver.params, "09-16", replace(m.driver.params["09-16"], category="Common"))
    page.refresh(m)
    _pump(multi, 0.5)
    page.x_vars[0].set(True)
    page.write()
    _pump(multi, 0.5)
    assert warned and drive.od[(0x3014, 0)] == 0 and "09-16" in page.note.cget("text")


def test_net_io_aborts_when_functions_changed_since_the_read(multi, monkeypatch):
    errors = []
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda *a, **k: errors.append(a))
    monkeypatch.setattr(multi, "confirm", lambda *a, **k: True)
    page, drive = _net_io(multi, {(9, 1): 8})  # X0 shown as ALM-RST
    drive.ram[(9, 1)] = 1  # changed elsewhere to FWD
    page.x_vars[0].set(True)
    page.write()
    _pump(multi, 1.0)
    assert drive.od[(0x3014, 0)] == 0 and errors


def test_net_io_writes_hidden_unassigned_inputs_as_zero(multi, monkeypatch):
    monkeypatch.setattr(multi, "confirm", lambda *a, **k: True)
    page, drive = _net_io(multi, {(9, 1): 1}, x=0b100)  # X2 is NC but set on the drive
    page.x_vars[0].set(True)
    page.write()
    _pump(multi, 1.0)
    assert drive.od[(0x3014, 0)] == 0b1


def test_net_io_without_a_parameter_file_refuses_to_send(app, monkeypatch):
    from dexmart import MockDrive
    from dexmart_hmi import app as app_mod

    warned = []
    monkeypatch.setattr("tkinter.messagebox.showwarning", lambda *a, **k: warned.append(a))
    monkeypatch.setattr(
        app_mod, "_mock_drives", lambda nodes: [MockDrive(6, firmware_version="ZZZZMD1V999 x")]
    )
    _connect(app)
    app.netio.show()
    _pump(app, 1.0)
    page = app.netio.page
    assert page.visible_bits == [] and "NC" not in page.note.cget("text")
    page.write()
    assert warned


def test_settings_file_of_the_wrong_shape_is_ignored(tmp_path, monkeypatch):
    from dexmart_hmi import theme
    from dexmart_hmi.__main__ import merge_settings
    from dexmart_hmi.i18n import lang, set_lang

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("APPDATA", str(tmp_path))
    path = theme._settings_path()
    path.parent.mkdir(parents=True)
    path.write_text("[]", encoding="utf-8")
    assert theme.load_settings() == {}
    path.write_text("[" * 100000 + "]" * 100000, encoding="utf-8")  # RecursionError inside json
    assert theme.load_settings() == {}
    path.write_text("[]", encoding="utf-8")
    defaults = {
        "backend": "socketcan",
        "channel": "can0",
        "bitrate": 1_000_000,
        "nodes": "6",
        "current": None,
        "sdo_timeout": 1.0,
    }
    assert merge_settings(defaults, {"connection": 5}, {}) == defaults
    merged = merge_settings(
        defaults,
        {
            "connection": {
                "node": 7,
                "sdo_timeout": 1e9,
                "bitrate": "fast",
                "channel": ["x"],
                "model": "PJI78",
                "drive_model": "PJI57",
            }
        },
        {},
    )
    assert merged["nodes"] == "7" and merged["sdo_timeout"] == 1.0 and merged["bitrate"] == 1_000_000
    assert merged["channel"] == "can0" and "model" not in merged and "drive_model" not in merged
    set_lang(["en"])
    assert lang() == "zh_TW"
    set_lang("en")
    assert lang() == "en"
    set_lang("zh_TW")


def test_pycan_transport_drops_frames_longer_than_8_bytes():
    can = pytest.importorskip("can")
    from dexmart.transport.pycan import PyCanTransport

    long = can.Message(arbitration_id=0x586, data=bytes(12), is_extended_id=False, is_fd=True)
    good = can.Message(arbitration_id=0x586, data=b"\x4b\x41\x60\x00\x40\x02\x00\x00", is_extended_id=False)
    t = PyCanTransport(bus=FakeBus([long, good]))
    assert t.recv(0.1) is None and t.recv(0.1) == Frame(0x586, bytes(good.data))


def test_emergency_stop_cancels_a_net_io_write_already_running(multi, monkeypatch):
    import dexmart_hmi.pages as pages_mod

    monkeypatch.setattr("tkinter.messagebox.showerror", lambda *a, **k: None)
    monkeypatch.setattr("tkinter.messagebox.showwarning", lambda *a, **k: None)
    monkeypatch.setattr(multi, "confirm", lambda *a, **k: True)
    page, drive = _net_io(multi, {(9, 1): 1})  # X0 = FWD
    import threading

    real = pages_mod._net_io_params
    started = threading.Event()

    def slow(m):
        started.set()
        time.sleep(0.4)  # the e-stop lands while the pre-write re-read is running
        return real(m)

    monkeypatch.setattr(pages_mod, "_net_io_params", slow)
    page.x_vars[0].set(True)
    page.write()
    _until(multi, started.is_set)
    multi.emergency_stop()
    _pump(multi, 1.0)
    assert drive.od[(0x3014, 0)] == 0  # the run command was not written after the stop


def test_emergency_stop_switches_off_the_net_io_inputs_this_window_switched_on(multi, monkeypatch):
    # bench 2026-11-16: FD did not stop a Net IO FWD run; the stops now write X = 0
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda *a, **k: None)
    monkeypatch.setattr(multi, "confirm", lambda *a, **k: True)
    page, drive = _net_io(multi, {(9, 1): 1})  # X0 = FWD
    page.x_vars[0].set(True)
    page.write()
    _until(multi, lambda: drive.od[(0x3014, 0)] == 1 and page.motion_on())
    multi.emergency_stop()
    _until(multi, lambda: drive.od[(0x3014, 0)] == 0)
    _until(multi, lambda: not page.x_vars[0].get() and not page.motion_on())  # the window re-read the drive


def test_mit_streamer_rejects_rates_outside_20_to_500():
    from dexmart.errors import ConfigError

    for bad in (0, -5, 19, 501, 100000):
        with pytest.raises(ConfigError):
            worker.MitStreamer(SimpleNamespace(send_mit=lambda *a: None), rate_hz=bad)
    assert worker.MitStreamer(SimpleNamespace(send_mit=lambda *a: None), rate_hz=500)._period == 0.002


@pytest.mark.parametrize("argv", [["--sdo-timeout", "nan"], ["--sdo-timeout", "0"], ["--bitrate", "12345"]])
def test_command_line_refuses_bad_connection_values(argv, monkeypatch):
    from dexmart_hmi.__main__ import main

    monkeypatch.setattr("dexmart_hmi.app.App", lambda s: pytest.fail(f"App started with {s}"))
    with pytest.raises(SystemExit) as exc:
        main(argv)
    assert exc.value.code == 2  # argparse error, before any window or adapter opens


@pytest.mark.parametrize("value", ["nan", "inf", "-1", "1e9"])
def test_settings_dialogs_refuse_a_bad_sdo_timeout(app, monkeypatch, value):
    from types import SimpleNamespace

    from dexmart_hmi.app import ConnectDialog, TimingDialog

    class Var:  # not tk.StringVar: its __del__ on a non-Tk thread warns in later tests
        def __init__(self, value):
            self.value = value

        def get(self):
            return self.value

        def set(self, value):
            self.value = value

    errors = []
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda *a, **k: errors.append(a))
    before = app.settings["sdo_timeout"]
    TimingDialog._ok(SimpleNamespace(app=app, sdo=Var(value), destroy=lambda: None))
    assert app.settings["sdo_timeout"] == before and errors
    s = {**app.settings, "sdo_timeout": value}
    dialog = SimpleNamespace(
        vars={k: Var(str(v)) for k, v in s.items()},
        result=None,
        rs485=Var(True),
        _searching=False,
        nametowidget=lambda name: app,
    )
    dialog.destroy = lambda: None
    ConnectDialog._ok(dialog)
    assert dialog.result is None and len(errors) == 2
    dialog.vars["sdo_timeout"].set("1.0")
    dialog.vars["bitrate"].set("12345")
    ConnectDialog._ok(dialog)
    assert dialog.result is None and len(errors) == 3


def test_monitor_interval_starts_at_50_ms_and_keeps_the_chosen_value(app, monkeypatch):
    from types import SimpleNamespace

    from dexmart_hmi import theme
    from dexmart_hmi.__main__ import merge_settings
    from dexmart_hmi.app import TimingDialog

    monitor = app.pages["monitor"]
    assert monitor.interval.get() == 50
    errors = []
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda *a, **k: errors.append(a))
    dialog = SimpleNamespace(app=app, sdo=SimpleNamespace(get=lambda: "0.5"), destroy=lambda: None)
    monitor.interval.set(300)
    TimingDialog._ok(dialog)
    assert theme.load_settings()["connection"]["monitor_ms"] == 300 and not errors
    for bad in (10, 6000):
        monitor.interval.set(bad)
        TimingDialog._ok(dialog)
        assert app.settings["monitor_ms"] == 300 and len(errors) == 1
        errors.clear()
    monitor.interval.set(20)
    TimingDialog._ok(dialog)
    assert app.settings["monitor_ms"] == 20 and not errors
    monitor.interval.set(300)
    TimingDialog._ok(dialog)
    defaults = {"backend": "mock", "channel": "can0", "nodes": "6"}
    assert merge_settings(defaults, {"connection": {"monitor_ms": 300}}, {})["monitor_ms"] == 300
    assert merge_settings(defaults, {"connection": {"monitor_ms": 20}}, {})["monitor_ms"] == 20
    for junk in (True, "300", 10, 6000, 2.5, None):
        assert "monitor_ms" not in merge_settings(defaults, {"connection": {"monitor_ms": junk}}, {})
    app.set_language("en")
    _pump(app, 0.5)
    assert app.pages["monitor"].interval.get() == 300


def _capture_monitor_jobs(app, monkeypatch):
    jobs = []
    monkeypatch.setattr(app.worker, "submit", lambda fn, done=None, error=None, **kw: jobs.append(done))
    return jobs


def test_monitor_waits_the_chosen_interval_down_to_20_ms_and_100_ms_while_motion_runs(app, monkeypatch):
    _connect(app)
    monitor = app.pages["monitor"]
    delays = []
    monkeypatch.setattr(monitor, "after", lambda ms, fn=None, *a: delays.append(ms) or "job")
    monitor.hold.set(True)
    for chosen, motion, expected in ((20, False, 20), (20, True, 100), (300, True, 300), (5, False, 20)):
        monitor.interval.set(chosen)
        monkeypatch.setattr(app, "motion_active", lambda motion=motion: motion)
        monitor._tick()
        assert delays[-1] == expected, (chosen, motion)


def test_motion_active_covers_mit_cia402_multidrive_and_minimaster(app, monkeypatch):
    _connect(app)
    assert not app.motion_active()
    monkeypatch.setattr(app, "mit_active", lambda: True)
    assert app.motion_active()
    monkeypatch.undo()
    monkeypatch.setattr(app.cia402, "active", lambda: True)
    assert app.motion_active()
    monkeypatch.undo()
    monkeypatch.setattr(app.minimaster, "drives", lambda: True)
    assert app.motion_active()
    monkeypatch.undo()
    monkeypatch.setattr(app.md_window.page, "driven", {6})
    assert app.motion_active()
    monkeypatch.undo()
    monkeypatch.setattr(app.netio.page, "motion_on", lambda: True)
    assert app.motion_active()
    monkeypatch.undo()
    monkeypatch.setattr(app.motor, "_net_io_written", True)  # an OD 3014h write or Net IO left X on
    assert app.motion_active()
    monkeypatch.undo()
    monkeypatch.setattr(app, "stopping", lambda: True)
    assert app.motion_active()
    monkeypatch.undo()
    assert not app.motion_active()


@pytest.mark.parametrize(("read_s", "interval_ms"), [(0.035, 20), (0.005, 50), (0.005, 20)])
def test_monitor_period_follows_the_read_time_through_the_real_worker(app, monkeypatch, read_s, interval_ms):
    """Period = max(read, interval) plus a few ms: a short read is not held to the idle pump's 30 ms grid."""
    _connect(app)
    monitor = app.pages["monitor"]
    _until(app, lambda: not monitor._pending)

    def slow_read():
        time.sleep(read_s)
        return {}

    monkeypatch.setattr(monitor, "_reader", lambda: slow_read)
    monitor.interval.set(interval_ms)
    monitor._reset_period()
    done_at = []
    monkeypatch.setattr(monitor, "_note_period", lambda: done_at.append(time.monotonic()))
    end = time.monotonic() + 1.5
    while time.monotonic() < end and len(done_at) < 25:
        app.update()
        time.sleep(0.001)
    gaps = sorted(b - a for a, b in zip(done_at, done_at[1:], strict=False))
    assert len(gaps) >= 10, gaps
    median = gaps[len(gaps) // 2]
    base = max(read_s, interval_ms / 1000)
    assert base * 0.95 <= median < base + 0.010, (
        f"median period {median * 1000:.1f} ms for a {read_s * 1000:.0f} ms read at {interval_ms} ms"
    )


def test_a_stale_monitor_result_cancelled_by_a_stop_starts_no_read(app, monkeypatch):
    from dexmart_hmi.worker import JobCancelled

    _connect(app)
    monitor = app.pages["monitor"]
    _until(app, lambda: not monitor._pending)
    jobs = _capture_monitor_jobs(app, monkeypatch)
    monitor.refresh()
    monitor._source_changed()
    monkeypatch.setattr(app, "stopping", lambda: True)
    jobs[0](JobCancelled("dropped by the emergency stop"))
    assert len(jobs) == 1


def test_monitor_does_not_catch_up_while_a_stop_runs_or_other_jobs_wait(app, monkeypatch):
    _connect(app)
    monitor = app.pages["monitor"]
    _until(app, lambda: not monitor._pending)
    monitor.hold.set(True)
    jobs = _capture_monitor_jobs(app, monkeypatch)
    monitor.hold.set(False)
    for blocker in ("stopping", "busy"):
        target = app if blocker == "stopping" else app.worker
        monkeypatch.setattr(target, blocker, lambda: True)
        monitor.refresh()
        monitor._tick()
        count = len(jobs)
        jobs[-1]({})
        assert len(jobs) == count and not monitor._due, blocker
        monkeypatch.setattr(target, blocker, lambda: False)
        if monitor._job is not None:
            monitor.after_cancel(monitor._job)
            monitor._job = None


@pytest.mark.parametrize("queue_busy", [False, True])
def test_monitor_starts_the_due_read_when_the_source_changed_during_a_read(app, monkeypatch, queue_busy):
    """The new source's tick is a regular read, not a catch-up: a busy queue does not skip it (5 s blank at 5000)."""
    _connect(app)
    monitor = app.pages["monitor"]
    _until(app, lambda: not monitor._pending)
    jobs = _capture_monitor_jobs(app, monkeypatch)
    monkeypatch.setattr(app.worker, "busy", lambda: queue_busy)
    monitor.refresh()
    assert len(jobs) == 1
    monitor._source_changed()  # its tick finds the old read still running
    assert len(jobs) == 1 and monitor._due
    jobs[0]({})  # the stale result: dropped, and the read for the new source starts now
    assert len(jobs) == 2 and monitor._pending and not monitor._due
    jobs[1]({})
    assert len(jobs) == 2  # no spurious second read


def test_timing_dialog_ok_applies_the_new_interval_at_once(app, monkeypatch):
    from dexmart_hmi.app import TimingDialog

    _connect(app)
    monitor = app.pages["monitor"]
    _until(app, lambda: not monitor._pending)
    monitor.interval.set(5000)
    monitor.after_cancel(monitor._job)
    monitor._tick()
    monitor._done_at = [1.0, 1.05]
    monitor.period_label.configure(text="50 ms")
    delays = []
    after = monitor.after
    monkeypatch.setattr(monitor, "after", lambda ms, fn=None, *a: delays.append(ms) or after(ms, fn, *a))
    monitor.interval.set(30)
    dialog = SimpleNamespace(app=app, sdo=SimpleNamespace(get=lambda: "0.5"), destroy=lambda: None)
    TimingDialog._ok(dialog)
    assert delays and delays[-1] == 30
    assert monitor._done_at == [] and monitor.period_label.cget("text") == ""
    monitor.interval.set(9000)  # typed into the live box, the dialog not confirmed
    monitor._tick()
    assert delays[-1] == 5000


def test_monitor_reads_again_at_once_when_a_tick_found_the_last_read_still_running(app, monkeypatch):
    _connect(app)
    monitor = app.pages["monitor"]
    _until(app, lambda: not monitor._pending)
    monitor.hold.set(True)
    jobs = _capture_monitor_jobs(app, monkeypatch)
    monitor.refresh()
    assert len(jobs) == 1 and monitor._pending
    monitor.hold.set(False)
    monitor._tick()  # the interval is up while the read is still running
    assert len(jobs) == 1
    jobs[0]({})
    assert (
        len(jobs) == 2 and monitor._pending
    )  # the next read starts when the slow one ends, not a tick later
    monitor.hold.set(True)
    jobs[1]({})
    assert len(jobs) == 2  # nothing was due and the page is held


def test_monitor_shows_the_period_between_completed_reads(app, monkeypatch):
    from types import SimpleNamespace

    import dexmart_hmi.pages as pages

    _connect(app)
    monitor = app.pages["monitor"]
    _until(app, lambda: not monitor._pending)
    monitor.hold.set(True)
    now = [100.0]
    monkeypatch.setattr(
        pages, "time", SimpleNamespace(monotonic=lambda: now[0], strftime=time.strftime, sleep=time.sleep)
    )
    jobs = _capture_monitor_jobs(app, monkeypatch)
    for step in (0.0, 0.040, 0.040, 0.040):
        now[0] += step
        monitor.refresh()
        jobs[-1]({})
    assert monitor.period_label.cget("text") == "40 ms"
    monitor.hold.set(False)
    monitor.hold.set(True)
    assert monitor.period_label.cget("text") == ""
    monitor.refresh()
    jobs[-1](RuntimeError("link"))
    assert monitor.period_label.cget("text") == ""


def test_saved_backend_that_no_longer_exists_falls_back_to_defaults(monkeypatch):
    from dexmart_hmi.__main__ import main, merge_settings

    defaults = {
        "backend": "socketcan",
        "channel": "can0",
        "bitrate": 1_000_000,
        "nodes": "6",
        "current": None,
        "sdo_timeout": 1.0,
    }
    old = {"connection": {"backend": "retired_backend", "channel": "/dev/ttyACM0", "nodes": "1-4"}}
    settings = merge_settings(defaults, old, {})
    assert settings == defaults  # the whole saved connection belonged to the removed backend
    soulde = {"connection": {"backend": "soulde_serial", "channel": "/dev/ttyACM0@2"}}  # removed 2026-11-11
    assert merge_settings(defaults, soulde, {}) == defaults
    with pytest.raises(SystemExit):  # the command line no longer offers the removed backend
        main(["--backend", "retired_backend"])


# --- CiA 402 page: mock/offline only (MockDrive's CiA 402 state machine); nothing here touches hardware ---
def _recorder(app, monkeypatch):
    """Dialogs are recorded instead of shown; confirm answers rec.answer (yes by default)."""
    rec = SimpleNamespace(app=app, asked=[], errors=[], warnings=[], answer=True)
    monkeypatch.setattr(
        app, "confirm", lambda title, text, motor=None, **k: rec.asked.append(text) or rec.answer
    )
    monkeypatch.setattr(
        "tkinter.messagebox.showerror", lambda title, text=None, **k: rec.errors.append(text or title)
    )
    monkeypatch.setattr(
        "tkinter.messagebox.showwarning", lambda title, text=None, **k: rec.warnings.append(text or title)
    )
    return rec


@pytest.fixture
def cia(app, monkeypatch):
    return _recorder(app, monkeypatch)


def _page(app):
    return app.cia402.page


def _set(entry, text):
    """Replaces the text of a ttk.Entry (the page uses no tk.StringVar, see pages.Cia402Page)."""
    entry.delete(0, "end")
    entry.insert(0, str(text))


def _ready(rec):
    """Connect (once), set RAM 01-11 = 5, show the CiA402 tab, press Prepare. Returns the current axis's drive."""
    app = rec.app
    if app.motor is None:
        _connect(app)
    drive = app.controller.transport.drives[app.motor.node]
    drive.ram[(1, 11)] = 5  # CIA402_CAN
    drive.ram[(5, 23)] = 500  # CAN timeout: PT Enable asks for it
    app.open_cia402()
    _page(app).do_prepare()
    _until(app, lambda: app.motor.cia402().prepared)
    return drive


def _enable(rec):
    """Waits until Enable has finished, its done callback included (_busy clears there)."""
    _page(rec.app).do_enable()
    _until(rec.app, lambda: _page(rec.app).center is not None and not _page(rec.app)._busy)


def _spy(calls, name, fn):
    def wrapper(*args, **kwargs):
        calls.append((name, args, kwargs))
        return fn(*args, **kwargs)

    return wrapper


def test_cia402_is_a_tool_window_not_a_tab(cia):
    app = cia.app
    _connect(app)
    shown = [t for t in app.notebook.tabs() if app.notebook.tab(t, "state") != "hidden"]  # OD is off (檢視)
    assert [app.notebook.tab(t, "text") for t in shown] == ["參數", "監視資料", "診斷"]
    assert _page(app).motor is app.motor and _page(app).center is None and not _page(app).active()
    assert not _page(app).shown()  # hidden: no SDO poll
    app.open_cia402()
    assert _page(app).shown() and app.cia402.state() == "normal"
    app.cia402._close()
    assert not _page(app).shown() and app.cia402.state() == "withdrawn"


def test_a_long_tab_label_is_not_cut_off(app):
    import tkinter.font

    app.deiconify()
    app.od_var.set(True)
    app._od_toggled()
    app.update()
    od = app.notebook.index(app.pages["od"])
    tab_width = sum(
        1
        for x in range(app.notebook.winfo_width())
        if app.notebook.identify(x, 12) and app.notebook.index(f"@{x},12") == od
    )
    label = tkinter.font.nametofont("TkDefaultFont").measure(app.notebook.tab(od, "text"))
    padding = int(app.tk.splitlist(app.tk.call("ttk::style", "lookup", "TNotebook.Tab", "-padding"))[0])
    assert tab_width - 2 * padding >= label


def test_cia402_every_mode_is_open_and_modes_lock_while_active(cia):
    from dexmart_hmi.i18n import T
    from dexmart_hmi.pages import CIA402_MODES

    app = cia.app
    _ready(cia)
    page = _page(app)
    # bench 2026-11-12: mode 4 gives no torque, so the PT panel sends Basic Joint Control (6060h = -1)
    assert [m[0] for m in CIA402_MODES] == ["pp", "pv", "pt", "hm"]
    assert list(page.mode_buttons) == list(page.panels) == ["pp", "pv", "pt", "hm"]
    assert [b.cget("text") for b in page.mode_buttons.values()] == [T(m[2]) for m in CIA402_MODES]
    assert [m[0] for m in CIA402_MODES if m[1] == -1] == ["pt"]
    page.pick_mode("pt")
    assert "disabled" not in page.enable_btn.state()
    assert "6060h = -1" in page.mode_title.cget("text")
    page.pick_mode("pv")
    assert page.mode_key == "pv" and "PJI106" not in page.mode_title.cget("text")
    page.pick_mode("pp")
    _enable(cia)
    page.pick_mode("hm")  # refused while enabled
    assert page.mode_key == "pp" and "Disable Voltage" in cia.warnings[-1]


def _enable_mode(rec, key):
    page = _page(rec.app)
    page.pick_mode(key)
    _enable(rec)
    assert not rec.errors and rec.app.motor.cia402().enabled


def test_cia402_pv_sends_velocity_within_vmax(cia):
    app = cia.app
    drive = _ready(cia)
    page = _page(app)
    _enable_mode(cia, "pv")
    assert drive.od[(0x6061, 0)] == 3
    _set(page.inputs["pv"], "1001")  # vmax 1000
    page.do_setpoint()
    assert "1000" in cia.warnings[-1] and drive.od[(0x606C, 0)] == 0
    _set(page.inputs["pv"], "-400")
    page.do_setpoint()
    _until(app, lambda: drive.od[(0x606C, 0)] == (-400) & 0xFFFFFFFF and not page._busy)
    asked = len(cia.asked)
    page.do_setpoint(zero=True)  # zero goes out without asking
    _until(app, lambda: drive.od[(0x606C, 0)] == 0 and not page._busy)
    assert len(cia.asked) == asked
    page.do_disable_voltage()
    _until(app, lambda: not app.motor.cia402().enabled)
    assert drive.od[(0x6083, 0)] == 200000  # PV profile acceleration


def test_cia402_pt_torque_is_capped_by_the_window_and_the_model(cia):
    app = cia.app
    drive = _ready(cia)
    page = _page(app)
    _enable_mode(cia, "pt")
    assert page.torque_cap == 100
    _set(page.inputs["pt"], "101")
    page.do_setpoint()
    assert "100" in cia.warnings[-1]
    assert drive.od[(0x6061, 0)] == 0xFF and page.tq_vmax == 100000  # Basic Joint Control
    _set(page.inputs["pt"], "-60")
    page.do_setpoint()
    _until(app, lambda: drive.od[(0x6071, 0)] == (-60) & 0xFFFF)  # PT ramps to it
    assert page._tq_running and "一直維持" in cia.asked[-1]  # the guard holds it until 歸零 or a stop
    _set(page.inputs["pt"], "30")
    page.do_setpoint()  # a new target goes to the running guard: no zero in between
    _until(app, lambda: drive.od[(0x6071, 0)] == 30)
    page.do_setpoint(zero=True)  # 歸零 ends the guard
    _until(app, lambda: drive.od[(0x6071, 0)] == 0 and not page._tq_running and not page._busy)
    page.do_disable_voltage()
    _until(app, lambda: not app.motor.cia402().enabled)


def test_cia402_pt_enable_need_the_drive_can_timeout(cia):
    app = cia.app
    drive = _ready(cia)
    page = _page(app)
    drive.ram[(5, 23)] = 0  # bench 2026-11-16: without 05-23 a pulled cable leaves the torque on
    page.pick_mode("pt")
    page.do_enable()
    _until(app, lambda: cia.errors and not page._busy)
    assert "05-23" in cia.errors.pop() and drive.controlwords == [] and drive.od[(0x6061, 0)] == 0


def test_cia402_pt_enable_is_refused_while_6072h_is_0(cia):
    app = cia.app
    drive = _ready(cia)
    page = _page(app)
    drive.od[(0x6072, 0)] = 0
    page.pick_mode("pt")
    page.do_enable()
    _until(app, lambda: cia.errors and not page._busy)
    assert "PT" in cia.errors[-1] and drive.controlwords == [] and drive.od[(0x6061, 0)] == 0


def test_cia402_homing_sets_speeds_from_vmax_and_starts_the_method(cia):
    app = cia.app
    drive = _ready(cia)
    page = _page(app)
    _enable_mode(cia, "hm")
    assert drive.od[(0x6099, 1)] == 1000 and drive.od[(0x6099, 2)] == 250
    _set(page.inputs["hm"], "200")
    page.do_homing()
    assert "-128" in cia.warnings[-1]
    _set(page.inputs["hm"], "37")
    page.do_homing()
    _until(app, lambda: app.motor.cia402().homing_status() == "attained" and not page._busy)
    assert drive.od[(0x6098, 0)] == 37 and "馬達不轉" in cia.asked[-1]


def test_cia402_homing_checks_the_method_against_the_drive_and_says_what_it_does(cia):
    """Bench 2026-11-16 (PJI106): 60E3h lists 1-14, 17-30, 33, 34, 37; 33 turns negative and 34 positive to the
    Z pulse. A method outside the list is not sent; 4-30 need a switch and are untested (1-3: bench 2026-11-17)."""
    app = cia.app
    drive = _ready(cia)
    page = _page(app)
    _enable_mode(cia, "hm")
    assert page._hm_methods == [*range(1, 15), *range(17, 31), 33, 34, 37]
    asked, words = len(cia.asked), len(drive.controlwords)
    for method in ("35", "15", "0"):
        _set(page.inputs["hm"], method)
        page.do_homing()
        assert f"method {method}" in cia.warnings[-1] and "33, 34, 37" in cia.warnings[-1]
    assert len(cia.asked) == asked and len(drive.controlwords) == words and drive.od[(0x6098, 0)] != 15
    cia.answer = False
    _set(page.inputs["hm"], "17")
    page.do_homing()
    assert "開關" in cia.asked[-1] and "一直轉" in cia.asked[-1] and len(drive.controlwords) == words
    for method, switch in (
        ("1", "負限位"),
        ("2", "正限位"),
        ("3", "原點開關"),
    ):  # bench 2026-11-17, Net IO as switch
        _set(page.inputs["hm"], method)
        page.do_homing()
        assert switch in cia.asked[-1]
    assert "已經 ON" in cia.asked[-1] and "往負方向" in cia.asked[-1]  # method 3, v8 17.6.5.3 case 2
    assert len(drive.controlwords) == words
    cia.answer = True
    _set(page.inputs["hm"], "34")
    page.do_homing()
    _until(app, lambda: drive.od[(0x6098, 0)] == 34 and not page._busy)
    assert "Z 相" in cia.asked[-1] and "34 往正方向" in cia.asked[-1]
    assert "250 inc/s" in cia.asked[-1] and "80 秒" in cia.asked[-1]  # vmax 1000: one motor turn at 250 inc/s


def test_cia402_homing_guard_sends_quick_stop_on_timeout_or_travel(cia):
    """Bench 2026-11-17: a method 1 run went 191800 inc before its (Net IO) switch came; the window had no guard."""
    app = cia.app
    drive = _ready(cia)
    page = _page(app)
    _enable_mode(cia, "hm")
    m = app.motor
    words = len(drive.controlwords)
    _set(page.inputs["hm"], "1")
    _set(page.hm_travel_inc, "0")
    page.do_homing()
    assert "行程上限" in cia.warnings[-1] and len(drive.controlwords) == words  # refused, never clipped
    _set(page.hm_travel_inc, "5000")
    _set(page.hm_timeout_s, "30")
    seen, real = [], page._homing_guard
    page._homing_guard = lambda *a: (seen.append(page._hm_run), real(*a))
    page.do_homing()
    # the job sets the watch, the poll hands its readings to the guard, the mock's "attained" ends it
    _until(app, lambda: any(run is not None and run[0] is m and run[3:] == (30, 5000) for run in seen))
    _until(app, lambda: page._hm_run is None and not page._busy)
    page._homing_guard = real
    assert drive.od[(0x6098, 0)] == 1 and "30 秒" in cia.asked[-1] and "5000 inc" in cia.asked[-1]
    warned = len(cia.warnings)
    page._hm_run = (m, time.monotonic(), 0, 30, 5000)
    now = time.monotonic() + 1
    page._homing_guard(m, 0x0337, 4000, now)  # searching, inside both limits
    page._homing_guard(
        m, 0x1337, 9000, now
    )  # home seen: 6064h counts from the new zero, travel is not compared
    assert page._hm_run is not None and len(cia.warnings) == warned
    words = len(drive.controlwords)
    page._homing_guard(m, 0x0337, -5001, now)
    app.update()  # the box opens from after(), outside the poll callback
    assert page._hm_run is None and "5000 inc" in cia.warnings[-1]
    _until(app, lambda: drive.controlwords[words:] == [0x02])  # quick stop
    page._hm_run = (m, time.monotonic() - 31, 0, 30, 5000)
    page._homing_guard(m, 0x0337, 0, now)
    app.update()
    assert page._hm_run is None and "30 秒" in cia.warnings[-1]
    page._hm_run = (m, time.monotonic(), 0, 30, 5000)
    page._homing_guard(
        m, 0x1737, 0, time.monotonic() - 5
    )  # read before the start (the last run's "attained")
    assert page._hm_run is not None
    page._homing_guard(m, 0x1737, 0, now)  # attained: the watch ends without a stop
    assert page._hm_run is None and len(cia.warnings) == warned + 2
    page._hm_run = (m, time.monotonic() - 31, 0, 30, 5000)
    page.do_halt()  # any stop of the window ends the watch
    assert page._hm_run is None


def test_cia402_second_homing_in_one_enable_is_refused(cia):
    """Bench 2026-11-17: bit 12 stays set after a homing, so a second run in the same Enable had no travel
    check (method 1 went 307000 inc). The start is refused until Disable voltage + Enable."""
    app = cia.app
    drive = _ready(cia)
    page = _page(app)
    _enable_mode(cia, "hm")
    _set(page.inputs["hm"], "34")
    page.do_homing()
    _until(
        app, lambda: drive.od[(0x6041, 0)] & 0x1000 and page._hm_run is None and not page._busy
    )  # attained
    words = len(drive.controlwords)
    _set(page.inputs["hm"], "1")
    page.do_homing()
    _until(app, lambda: cia.errors and not page._busy)
    assert "Disable voltage" in cia.errors[-1] and len(drive.controlwords) == words and page._hm_run is None
    _set(page.inputs["hm"], "37")  # does not move: allowed
    page.do_homing()
    _until(app, lambda: len(drive.controlwords) > words and not page._busy)
    page.do_disable_voltage()
    _until(app, lambda: not app.motor.cia402().enabled)
    cia.errors.clear()
    _enable_mode(cia, "hm")
    _set(page.inputs["hm"], "1")
    page.do_homing()
    _until(app, lambda: drive.od[(0x6098, 0)] == 1 and not page._busy)


def test_cia402_closing_the_window_while_enabled_sends_disable_voltage(cia):
    app = cia.app
    drive = _ready(cia)
    _enable(cia)
    app.cia402._close()
    _until(app, lambda: drive.controlwords[-1] == 0x00)  # disable voltage
    assert _page(app).center is None and not _page(app).shown()


def test_cia402_prepare_refuses_ram_01_11_other_than_5(cia):
    app = cia.app
    _connect(app)
    drive = app.controller.transport.drives[6]  # RAM 01-11 stays 6 (MIT)
    _page(app).do_prepare()
    _until(app, lambda: cia.errors)
    assert "01-11" in cia.errors[0] and not app.motor.cia402().prepared
    assert drive.controlwords == [] and drive.od[(0x6061, 0)] == 0  # nothing enabled, no mode written


def test_cia402_enable_sends_the_documented_sequence_and_records_the_center(cia):
    app = cia.app
    drive = _ready(cia)
    drive.od[(0x6064, 0)] = 12345  # the center is the real position, not 0
    c = app.motor.cia402()
    calls = []
    for name in ("set_velocity_limit", "set_mode", "set_profile", "enable_operation"):
        setattr(c, name, _spy(calls, name, getattr(c, name)))
    _enable(cia)
    assert [name for name, _args, _kwargs in calls] == [
        "set_velocity_limit",
        "set_mode",
        "set_profile",
        "enable_operation",
    ]
    assert calls[0][1] == (1000,) and calls[1][1] == (1,) and calls[1][2] == {"confirm": True}
    assert calls[2][2] == {"velocity": 1000, "acceleration": 200000, "deceleration": 200000, "confirm": True}
    assert calls[3][2]["confirm"] is True and calls[3][2].keys() == {"confirm", "stop"}
    assert drive.od[(0x6061, 0)] == 1 and drive.od[(0x6081, 0)] == 1000
    assert drive.od[(0x6083, 0)] == 200000 and drive.od[(0x6084, 0)] == 200000
    assert drive.controlwords == [0x06, 0x07, 0x0F]  # shutdown, switch on, enable operation
    assert _page(app).center == 12345 and c.enabled and len(cia.asked) == 1


def test_cia402_move_inside_the_window_is_absolute(cia):
    app = cia.app
    drive = _ready(cia)
    drive.od[(0x6064, 0)] = 12345
    _enable(cia)
    c = app.motor.cia402()
    calls = []
    c.move_to = _spy(calls, "move_to", c.move_to)
    _set(_page(app).target, "12845")  # center + 500: the window edge is allowed
    base = len(drive.controlwords)
    _page(app).do_move()
    # the move can finish before the controlword that clears the new set-point bit: wait for both
    _until(app, lambda: drive.od[(0x6064, 0)] == 12845 and len(drive.controlwords) >= base + 3)
    assert calls == [("move_to", (12845,), {"relative": False, "confirm": True})]
    assert drive.od[(0x607A, 0)] == 12845
    assert drive.controlwords[base:] == [0x2F, 0x3F, 0x2F]  # PP set-point, no relative bit (0x40)


def test_cia402_move_outside_the_window_is_refused_and_sends_nothing(cia):
    app = cia.app
    drive = _ready(cia)
    drive.od[(0x6064, 0)] = 12345
    _enable(cia)
    before = (list(drive.controlwords), drive.od[(0x607A, 0)], len(cia.asked))
    for target in ("12846", "11844"):  # center + 501 and center - 501
        _set(_page(app).target, target)
        _page(app).do_move()
    _pump(app, 0.3)
    assert len(cia.warnings) == 2 and cia.errors == []
    assert "11845 ~ 12845" in cia.warnings[-1]  # the refusal names the range that can be entered
    assert (list(drive.controlwords), drive.od[(0x607A, 0)], len(cia.asked)) == before


def test_cia402_window_above_50000_and_non_integer_inputs_are_refused(cia):
    app = cia.app
    drive = _ready(cia)
    _enable(cia)
    before = (list(drive.controlwords), len(cia.asked))
    _set(_page(app).target, "0")
    for window in ("50001", "0", "1.5", "", "abc"):
        _set(_page(app).window_inc, window)
        _page(app).do_move()
    assert len(cia.warnings) == 5 and cia.errors == []
    assert (list(drive.controlwords), len(cia.asked)) == before


def test_cia402_vmax_and_acc_limits_are_refused_before_anything_is_sent(cia):
    app = cia.app
    drive = _ready(cia)
    page = _page(app)
    for var, value in (
        (page.vmax_inc, "10001"),
        (page.vmax_inc, "0"),
        (page.acc_inc, "1000001"),
        (page.acc_inc, "2.0"),
    ):
        _set(var, value)
        page.do_enable()
    assert len(cia.warnings) == 4 and cia.asked == []
    assert drive.od[(0x6061, 0)] == 0 and drive.controlwords == [] and page.center is None


def test_cia402_quick_stop_and_disable_voltage_send_the_controlword_without_asking(cia):
    app = cia.app
    drive = _ready(cia)
    _enable(cia)
    asked = len(cia.asked)
    _page(app).do_quick_stop()
    _until(app, lambda: drive.controlwords[-1:] == [0x02])
    _page(app).do_disable_voltage()
    _until(app, lambda: drive.controlwords[-1:] == [0x00] and not _page(app).active())
    assert drive.controlwords == [0x06, 0x07, 0x0F, 0x02, 0x00]
    assert len(cia.asked) == asked and cia.errors == []


def test_cia402_stop_is_not_queued_behind_a_running_job_and_a_queued_move_refuses(cia):
    import threading

    app = cia.app
    drive = _ready(cia)
    _enable(cia)
    gate = threading.Event()
    app.worker.submit(gate.wait)  # the Worker thread is busy until the gate opens
    _set(_page(app).target, "100")
    _page(app).do_move()  # queued behind the gate (confirm answers yes)
    _page(app).do_quick_stop()
    _until(app, lambda: drive.controlwords[-1:] == [0x02])  # the stop went out while the gate was closed
    gate.set()
    _until(app, lambda: cia.errors)  # the queued Move saw the stop and refused
    _pump(app, 0.3)
    assert drive.controlwords == [0x06, 0x07, 0x0F, 0x02] and drive.od[(0x607A, 0)] == 0


def test_cia402_stop_that_lands_during_enable_is_undone(cia, monkeypatch):
    app = cia.app
    drive = _ready(cia)
    c = app.motor.cia402()
    real = c.enable_operation

    def stop_lands_during_the_walk(**kwargs):
        real(**kwargs)
        app.stop_gen += 1  # what a stop button does while the walk runs

    monkeypatch.setattr(c, "enable_operation", stop_lands_during_the_walk)
    _page(app).do_enable()
    _until(app, lambda: cia.errors and drive.controlwords[-1:] == [0x00] and not c.enabled)
    assert _page(app).center is None and not _page(app).active()


def test_cia402_failed_re_enable_drops_the_old_center_and_move_is_refused(cia, monkeypatch):
    """A disable that did not come from the page button (the emergency stop does this) keeps the page's center.
    If the next Enable fails after the drive is energized, the old center must not survive for a Move."""
    app = cia.app
    drive = _ready(cia)
    drive.od[(0x6064, 0)] = 12345
    _enable(cia)
    c = app.motor.cia402()
    c.disable_voltage()  # SDK side only: the page's center is not cleared by this
    assert not c.enabled and _page(app).center == 12345

    def position_lost(*args, **kwargs):
        raise SdoTimeoutError("position read lost")

    monkeypatch.setattr(c, "position", position_lost)
    _page(app).do_enable()
    _until(app, lambda: cia.errors and not _page(app)._busy)
    assert c.enabled and _page(app).center is None  # energized by the walk, window gone
    before = (list(drive.controlwords), drive.od[(0x607A, 0)], len(cia.asked))
    _set(_page(app).target, "12845")  # 500 inc from the old center: inside the old window
    _page(app).do_move()
    _pump(app, 0.3)
    assert cia.warnings and (list(drive.controlwords), drive.od[(0x607A, 0)], len(cia.asked)) == before


def test_cia402_disable_voltage_button_clears_the_center(cia):
    from dexmart_hmi.i18n import T

    app = cia.app
    drive = _ready(cia)
    drive.od[(0x6064, 0)] = 12345
    _enable(cia)
    _page(app).do_disable_voltage()
    _until(app, lambda: not _page(app).active())
    assert _page(app).center is None
    assert _page(app).center_text.cget("text") == T("尚未 Enable：沒有安全窗口中心")
    assert drive.controlwords[-1:] == [0x00] and cia.errors == []


def test_cia402_withdrawal_still_runs_when_position_fails_after_a_stop(cia, monkeypatch):
    app = cia.app
    drive = _ready(cia)
    c = app.motor.cia402()
    real_enable = c.enable_operation
    real_position = c.position
    walking = []

    def enable_then_stop(**kwargs):
        real_enable(**kwargs)
        app.stop_gen += 1  # what a stop button does while the walk runs
        walking.append(True)

    def position_lost(*args, **kwargs):
        if walking:  # the Enable's read after the stop; reads before it go through
            raise SdoTimeoutError("position read lost")
        return real_position(*args, **kwargs)

    monkeypatch.setattr(c, "enable_operation", enable_then_stop)
    monkeypatch.setattr(c, "position", position_lost)
    _page(app).do_enable()
    _until(app, lambda: cia.errors)
    assert drive.controlwords[-1:] == [0x00] and not c.enabled  # withdrawn although position() raised
    assert _page(app).center is None and not _page(app).active()


def test_cia402_polling_runs_only_while_the_window_is_shown(cia, monkeypatch):
    from dexmart.cia402 import Cia402

    app = cia.app
    _connect(app)
    reads = []
    real = Cia402.statusword
    monkeypatch.setattr(Cia402, "statusword", lambda self: reads.append(1) or real(self))
    _pump(app, 0.6)
    assert reads == []  # the CiA 402 window is hidden: no CiA 402 read
    app.open_cia402()
    _until(app, lambda: len(reads) >= 3)  # about 5 Hz
    app.cia402._close()
    _pump(app, 0.5)
    hidden = len(reads)
    _pump(app, 0.8)
    assert len(reads) == hidden
    app.disconnect()
    _pump(app, 0.5)
    gone = len(reads)
    _pump(app, 0.8)
    assert len(reads) == gone and _page(app).motor is None and _page(app)._job is None


def test_cia402_axis_switch_is_refused_while_the_drive_is_enabled(multi, monkeypatch):
    rec = _recorder(multi, monkeypatch)
    _ready(rec)
    _enable(rec)
    multi.select_axis(7)
    _pump(multi, 0.3)
    assert multi.motor.node == 6 and rec.warnings
    _page(multi).do_disable_voltage()
    _until(multi, lambda: not _page(multi).active())
    multi.select_axis(7)
    assert multi.motor.node == 7


def test_cia402_language_change_is_refused_while_the_drive_is_enabled(cia):
    from dexmart_hmi.i18n import lang

    app = cia.app
    _ready(cia)
    _enable(cia)
    app.set_language("en")
    _pump(app, 0.3)
    assert cia.warnings and lang() == "zh_TW" and app.motor is not None


def test_cia402_fault_reset_sends_the_two_word_sequence_without_asking(cia):
    app = cia.app
    drive = _ready(cia)
    drive.od[(0x6041, 0)] = 0x0008  # fault
    _page(app).do_fault_reset()
    _until(app, lambda: drive.controlwords[-2:] == [0x00, 0x80])
    assert cia.asked == [] and cia.errors == []
    app.motor.cia402().prepared = False  # e.g. the HMI was restarted on a drive left in fault
    sent = len(drive.controlwords)
    _page(app).do_fault_reset()
    assert cia.warnings[-1] == "請先 Prepare" and len(drive.controlwords) == sent


def test_cia402_prepare_first_refusal_opens_no_box_while_mit_streams(cia, monkeypatch):
    app = cia.app
    _ready(cia)
    app.motor.cia402().prepared = False
    monkeypatch.setattr(app, "mit_active", lambda: True)
    _page(app).do_fault_reset()
    assert cia.warnings == [] and "請先 Prepare" in app.status_label.cget("text")


def test_cia402_estimated_angle_uses_the_stated_factors():
    from dexmart_hmi.pages import estimated_output_deg

    assert estimated_output_deg(0) == 0.0 and estimated_output_deg(180000) == 360.0
    assert estimated_output_deg(500) == 1.0  # 20000 inc per motor rev x gear ratio 9


def test_cia402_failed_stop_stays_reported_as_a_box(cia, monkeypatch):
    app = cia.app
    _ready(cia)
    _enable(cia)

    def link_down(*args, **kwargs):
        raise OSError("link down")

    monkeypatch.setattr(app.motor.cia402(), "quick_stop", link_down)
    _page(app).do_quick_stop()
    _until(app, lambda: cia.errors)  # reported by _tick, on the Tk thread
    _pump(app, 0.5)  # the polls that follow must not hide it (a status-bar note would be overwritten)
    assert len(cia.errors) == 1 and "Quick stop" in cia.errors[0] and "link down" in cia.errors[0]


def _log_rows(path):
    import csv

    with path.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def test_cia402_log_gets_poll_enable_and_move_rows(cia, tmp_path, monkeypatch):
    import re

    from dexmart_hmi import pages

    path = tmp_path / "hmi_cia402.csv"
    monkeypatch.setattr(pages, "cia402_log_path", lambda: path)
    app = cia.app
    drive = _ready(cia)
    drive.od[(0x6064, 0)] = 12345
    _enable(cia)
    _set(_page(app).target, "12845")
    _page(app).do_move()
    _until(app, lambda: any(r["event"] == "move" and r["detail"] == "ok" for r in _log_rows(path)))
    _until(app, lambda: any(r["position"] == "12845" for r in _log_rows(path) if r["event"] == "poll"))
    rows = _log_rows(path)
    assert path.read_text(encoding="utf-8").splitlines()[0] == (
        "time,node,event,state,statusword,mode,position,target_reached,center,detail"
    )
    assert [r["detail"] for r in rows if r["event"] == "enable"] == [
        "start mode=1 vmax=1000 acc=200000 torque=None",
        "ok",
    ]
    assert [r["detail"] for r in rows if r["event"] == "move"] == ["start target=12845 N=500", "ok"]
    enable_ok = [r for r in rows if r["event"] == "enable"][-1]
    assert enable_ok["node"] == "6" and enable_ok["center"] == "12345" and enable_ok["state"] == ""
    poll = [r for r in rows if r["event"] == "poll"]
    assert poll and all(r["detail"] == "" and r["node"] == "6" for r in poll)
    assert all(re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}", r["time"]) for r in rows)
    assert all(re.fullmatch(r"[0-9A-F]{4}h", r["statusword"]) for r in poll)
    running = [r for r in poll if r["state"] == "operation_enabled"]
    assert running and running[-1]["mode"] == "1" and running[-1]["center"] == "12345"
    assert running[-1]["position"] == "12845"


def test_cia402_log_write_failure_is_reported_once_and_stop_still_works(cia, tmp_path, monkeypatch, capsys):
    from dexmart_hmi import pages

    blocker = tmp_path / "a_file"
    blocker.write_text("not a directory")
    # the log's parent is a regular file, so mkdir raises an OSError
    monkeypatch.setattr(pages, "cia402_log_path", lambda: blocker / "hmi_cia402.csv")
    monkeypatch.setattr(pages, "_cia402_log_warned", False)
    app = cia.app
    drive = _ready(cia)
    _enable(cia)
    pages._cia402_log("poll", 6, None)  # a direct call must not raise
    _page(app).do_quick_stop()
    _until(app, lambda: drive.controlwords[-1:] == [0x02])
    _pump(app, 0.5)  # several poll ticks, each one fails to log
    err = capsys.readouterr().err
    assert err.count("hmi_cia402.csv") == 1 and "Traceback" not in err
    assert cia.errors == [] and cia.warnings == []


def test_cia402_angle_and_target_show_the_offset_from_the_center(cia):
    from dexmart_hmi.i18n import T
    from dexmart_hmi.pages import estimated_output_deg

    app = cia.app
    drive = _ready(cia)
    page = _page(app)
    drive.od[(0x6064, 0)] = 12345
    _set(page.target, "12845")
    _until(
        app, lambda: page.readout["pos"].cget("text") == "12345 inc" and page.target_deg.cget("text") == "—"
    )
    assert page.readout["deg"].cget("text") == "—"  # no center before Enable
    _enable(cia)  # center = 12345
    offset = T("相對中心 {x} inc ≈ {y}°（估算值，僅供參考）", x="+500", y=f"{estimated_output_deg(500):+.2f}")
    drive.od[(0x6064, 0)] = 12845
    _until(app, lambda: page.readout["deg"].cget("text") == offset)
    assert page.target_deg.cget("text") == offset
    before = drive.od[(0x607A, 0)]
    cia.answer = False  # decline the Move dialog: the text is checked, nothing is sent
    page.do_move()
    assert offset in cia.asked[-1] and drive.od[(0x607A, 0)] == before


def test_an_om11_drive_with_its_published_file_connects_with_control(app, monkeypatch):
    from dexmart import MockDrive
    from dexmart_hmi import app as app_mod

    drive = MockDrive(6, device_name="01-OM11C-N010RE", firmware_version="OM11MD1V102b 2026092110")
    monkeypatch.setattr(app_mod, "_mock_drives", lambda nodes: [drive])
    _connect(app)
    text = app.conn_text.cget("text")
    assert app.motor.control_allowed and "不可控制" not in text and "型號" not in text
    assert "01-OM11C-N010RE" in text and "OM11MD1V102b 2026092110" in text


def test_connect_with_firmware_abort_is_online_raw_only(app, monkeypatch):
    from dexmart import MockDrive
    from dexmart_hmi import app as app_mod

    drive = MockDrive(6)
    del drive.strings[0x100A]  # firmware string answers abort 06020000
    monkeypatch.setattr(app_mod, "_mock_drives", lambda nodes: [drive])
    _connect(app)
    text = app.conn_text.cget("text")
    assert 6 in app.online and "UNKNOWN" in text and "原始" in text
    params = app.pages["params"]
    _pump(app, 0.5)
    rows = params.tree.get_children()
    assert rows == ("no-file",) and "參數檔" in str(params.tree.item("no-file", "values"))
    _until(app, lambda: app.pages["monitor"].tree.exists("no-ddi2"), 5.0)


def test_firmware_of_another_build_date_with_the_same_file_has_full_control(app, monkeypatch):
    from dexmart import MockDrive
    from dexmart_hmi import app as app_mod

    monkeypatch.setattr(
        app_mod, "_mock_drives", lambda nodes: [MockDrive(6, firmware_version="OMS2MD1V100b 2099010100X")]
    )
    _connect(app)
    assert "不可控制" not in app.conn_text.cget("text") and app.motor.control_allowed


def test_any_device_name_controls_and_confirms_name_the_node(app, monkeypatch):
    from dexmart import MockDrive
    from dexmart_hmi import app as app_mod

    drive = MockDrive(6)
    drive.strings[0x1008] = "test"
    monkeypatch.setattr(app_mod, "_mock_drives", lambda nodes: [drive])
    _connect(app)
    m = app.motor
    assert m.control_allowed and "test" in app.conn_text.cget("text")
    asked = []
    monkeypatch.setattr(app_mod.messagebox, "askyesno", lambda title, text, **k: asked.append(text) or False)
    assert app.confirm("Enable", "go?", m) is False
    assert asked == ["Node 6\n\ngo?"]


def test_connect_with_duplicate_external_file_still_connects(app, monkeypatch, tmp_path):
    from importlib.resources import files

    import dexmart.driverlist as driverlist

    bundled = files("dexmart").joinpath("data", "driverlist", "OMS2MD1_V0100_Note_CH.mdi2")
    for name in ("X.mdi2", "X (1).mdi2"):
        (tmp_path / name).write_text(bundled.read_text(encoding="utf-8-sig"), encoding="utf-8")
    monkeypatch.setattr(driverlist, "EXTERNAL_DIR", tmp_path)
    _connect(app)
    assert "原始" in app.conn_text.cget("text") and "duplicate" in app.motor.driver_error
    _pump(app, 0.5)
    assert app.pages["params"].tree.exists("no-file")  # on_connected ran


# ---------------------------------------------------------------- log file, crash handler, diagnostics bundle


def test_log_setup_writes_daily_file_and_prunes_old(tmp_path):
    import logging

    from dexmart_hmi import log

    (tmp_path / "hmi-20200101.log").write_text("old", encoding="utf-8")
    path = log.setup(tmp_path)
    assert path.parent == tmp_path and path.name == time.strftime("hmi-%Y%m%d.log")
    assert not (tmp_path / "hmi-20200101.log").exists()  # older than 14 days: pruned
    log.info("scan", channel="can0", nodes=[6])
    logging.getLogger("dexmart.motor").warning("sdk warning")  # the SDK loggers land in the same file
    text = path.read_text(encoding="utf-8")
    assert "scan channel='can0' nodes=[6]" in text and "sdk warning" in text
    log.setup(None)  # detach, so later tests do not keep writing here


def test_log_setup_unwritable_returns_none(tmp_path):
    from dexmart_hmi import log

    (tmp_path / "f.txt").write_text("", encoding="utf-8")
    assert log.setup(tmp_path / "f.txt" / "logs") is None


def _log_text(tmp_path):
    return "".join(
        p.read_text(encoding="utf-8") for p in (tmp_path / "dexmart_hmi" / "logs").glob("hmi-*.log")
    )


def test_connect_writes_log_with_identity(app, tmp_path):
    _connect(app)
    text = _log_text(tmp_path)
    assert "start" in text and "Dexmart HMI" in text
    assert "node=6 online" in text and "device='01-OMS2C-N015RE'" in text and "OMS2MD1V100b" in text
    assert "model=" not in text.split("node=6 online")[1].split("\n")[0]


def test_run_logs_action_outcome(app, tmp_path, monkeypatch):
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda *a, **k: None)
    app.run(lambda: 1 / 0, None, "Alarm Reset")
    app.run(lambda: None, None, "Set Zero")
    # the outcome is logged by the Tk-thread callback, so wait for the log line, not for the job
    _until(app, lambda: "what='Set Zero' ok" in _log_text(tmp_path), 5.0)
    text = _log_text(tmp_path)
    assert (
        "action what='Alarm Reset' error='ZeroDivisionError" in text and "action what='Set Zero' ok" in text
    )


def test_tk_callback_exception_is_logged_and_shown(app, tmp_path, monkeypatch):
    shown = []
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda title, text, **k: shown.append(text))
    try:
        raise ValueError("boom in a callback")
    except ValueError:
        import sys

        app.report_callback_exception(*sys.exc_info())
    text = _log_text(tmp_path)
    assert "Traceback" in text and "boom in a callback" in text
    assert shown and "boom in a callback" in shown[0] and "hmi-" in shown[0]  # the dialog names the log file


def test_crash_while_mit_runs_goes_to_the_status_bar_not_a_modal(app, tmp_path, monkeypatch):
    shown = []
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda *a, **k: shown.append(a))
    monkeypatch.setattr(app.mit, "active", lambda: True)  # a modal box would hide the stop button
    try:
        raise ValueError("boom while streaming")
    except ValueError:
        import sys

        app.report_callback_exception(*sys.exc_info())
    assert not shown and "boom while streaming" in app.status_label.cget("text")
    assert "boom while streaming" in _log_text(tmp_path)


def test_crash_dialog_is_not_nested(app, monkeypatch):
    """A periodic callback that fails every time must not stack one dialog on another."""
    import sys

    shown = []

    def showerror(title, text, **k):
        shown.append(text)
        if len(shown) == 1:  # while the first dialog is open, the next error arrives
            app.report_callback_exception(ValueError, ValueError("second"), None)

    monkeypatch.setattr("tkinter.messagebox.showerror", showerror)
    try:
        raise ValueError("first")
    except ValueError:
        app.report_callback_exception(*sys.exc_info())
    assert len(shown) == 1 and "first" in shown[0]


def test_export_diagnostics_bundle(app, tmp_path, monkeypatch):
    import zipfile

    from dexmart_hmi import pages

    _connect(app)
    monkeypatch.setattr(pages, "CIA402_LOG_MAX", 10)  # the second row moves the first file to .csv.1
    for event in ("one", "two", "three"):
        pages._cia402_log(event, 6, None)
    dest = tmp_path / "diag.zip"
    assert app.export_diagnostics(dest) == dest
    with zipfile.ZipFile(dest) as z:
        names = z.namelist()
        assert any(n.startswith("logs/hmi-") for n in names) and "settings.json" in names
        assert "hmi_cia402.csv" in names and "hmi_cia402.csv.1" in names
        info = z.read("info.txt").decode("utf-8")
    assert "Dexmart HMI" in info and "OMS2MD1V100b" in info and "node=6" in info


def test_text_columns_are_as_wide_as_their_longest_text(app):
    """User 2026-11-17: the horizontal scrollbar had nothing to scroll; long descriptions were cut (the
    diagnosis page first, then the monitor page in a small window)."""
    from tkinter import font as tkfont

    _connect(app)
    font = tkfont.nametofont("TkDefaultFont")
    for name in ("diag", "monitor", "params"):
        tree = app.pages[name].tree
        app.notebook.select(app.pages[name])
        _until(app, lambda tree=tree: len(tree.get_children()) > 5)
        _pump(app, 0.3)  # the idle fit after the rows
        cols = list(tree["columns"])
        for col in (c for c in cols if c in ("name", "source", "desc")):
            j = cols.index(col)
            longest = max(font.measure(str(tree.item(i, "values")[j])) for i in tree.get_children())
            assert tree.column(col, "width") >= longest and not tree.column(col, "stretch"), (name, col)
    assert max(font.measure(r.description or "") for r in app.pages["diag"].rows.values()) > 420


def test_start_up_does_not_connect(app):
    """User 2026-11-17: no automatic connect; the operator presses ✔."""
    _pump(app, 1.0)
    assert app.controller is None and not app._connecting and not hasattr(app, "auto_connect")


def test_connect_dialog_offers_only_this_os_interfaces(monkeypatch):
    from dexmart_hmi import app as hmi_app

    monkeypatch.setattr(hmi_app.sys, "platform", "linux")
    assert hmi_app.user_backends() == ["socketcan", "uart"]
    monkeypatch.setattr(hmi_app.sys, "platform", "win32")
    assert hmi_app.user_backends() == ["gs_usb", "uart"]
    assert hmi_app.backend_label("socketcan") == "gs_usb（SocketCAN）"
    assert hmi_app.backend_label("gs_usb") == "gs_usb"


def test_auto_search_keeps_to_the_interface_family_selected(monkeypatch):
    from dexmart_hmi import app as hmi_app

    monkeypatch.setattr(hmi_app.sys, "platform", "win32")
    assert hmi_app.search_backends("gs_usb") == ["gs_usb"]
    assert hmi_app.search_backends("uart") == ["uart"]
    monkeypatch.setattr(hmi_app.sys, "platform", "linux")
    assert hmi_app.search_backends("socketcan") == ["socketcan"]
    assert hmi_app.search_backends("gs_usb") == ["socketcan"]
    assert hmi_app.search_backends("uart") == ["uart"]
    assert hmi_app.search_backends("mock") == ["mock"]
    assert hmi_app.search_backends("mock-uart") == ["mock-uart"]


def test_connect_dialog_shows_labels_and_keeps_backend_names(app, monkeypatch):
    from dexmart_hmi import app as hmi_app

    monkeypatch.setattr(hmi_app.sys, "platform", "linux")
    dialog = hmi_app.ConnectDialog(app, {**app.settings, "backend": "socketcan"})
    try:
        boxes = [w for w in _all_widgets(dialog) if w.winfo_class() == "TCombobox" and w.cget("width") == 18]
        box = boxes[0]
        assert box.get() == "gs_usb（SocketCAN）"
        assert list(box.cget("values")) == ["gs_usb（SocketCAN）", "UART"]
        box.current(1)
        box.event_generate("<<ComboboxSelected>>")
        assert dialog.vars["backend"].get() == "uart"
        dialog.update()
        assert dialog.protocol_box.get() == "Modbus RTU"
        assert dialog.search_button.grid_info() and not dialog.nodes_hint.grid_info()
        dialog.protocol_box.current(1)
        dialog.protocol_box.event_generate("<<ComboboxSelected>>")
        assert dialog.vars["protocol"].get() == "ascii"
        dialog.rs485.set(False)
        dialog._rs485_changed()
        assert dialog.slave_entry.instate(["disabled"])
        baud_box = dialog.rows[3][1]
        baud_box.set("9600")
        assert dialog.vars["baud"].get() == "9600"
        box.current(0)
        box.event_generate("<<ComboboxSelected>>")
        assert dialog.vars["backend"].get() == "socketcan"
    finally:
        dialog.destroy()


def _all_widgets(w):
    for c in w.winfo_children():
        yield c
        yield from _all_widgets(c)


def test_mit_snap_value_keeps_the_step_and_drops_float_noise():
    from dexmart_hmi.pages import snap_value

    assert snap_value(0.48684210526315796, 0.001, 4, -12.0, 12.0) == 0.487
    assert snap_value(1.23456, 0.1, 2, -12.0, 12.0) == 1.2
    assert snap_value(42.6, 1.0, 1, 0.0, 100.0) == 43.0
    assert snap_value(-0.0001, 0.001, 4, -12.0, 12.0) == 0.0
    assert str(snap_value(-0.0001, 0.001, 4, -12.0, 12.0)) == "0.0"  # no "-0.0"
    assert snap_value(0.3, 0.1, 2, -12.0, 12.0) == 0.3  # 0.30000000000000004 before rounding


def test_mit_snap_value_never_leaves_the_range():
    from dexmart_hmi.pages import MitPage, snap_value

    assert snap_value(1.75, 0.1, 2, -1.75, 1.75) == 1.7
    assert snap_value(-1.75, 0.1, 2, -1.75, 1.75) == -1.7
    assert snap_value(1.2345, 0.1, 2, -1.75, 1.75) == 1.2
    assert snap_value(2.005, 0.01, 3, -2.005, 2.005) == 2.0
    assert snap_value(-2.005, 0.01, 3, -2.005, 2.005) == -2.0
    for key, _label, lo, hi, _init, digits, step in MitPage.FIELDS:
        for end in (lo, hi):
            assert lo <= snap_value(end, step, digits, lo, hi) <= hi, key


def test_mit_page_slider_dragged_to_an_end_stays_inside_the_field_range(app):
    from dexmart_hmi.pages import MitPage

    page = MitPage(app, app)
    try:
        scales = [w for w in _all_widgets(page) if w.winfo_class() == "TScale"]
        for scale, (key, _label, lo, hi, _init, _digits, _step) in zip(scales, MitPage.FIELDS):
            for end in (lo, hi):
                scale.tk.call(scale.cget("command"), str(end))
                assert lo <= page.vars[key].get() <= hi, (key, end)
    finally:
        page.destroy()


def test_mit_page_fields_slider_snaps_and_feedback_digits(app):
    from types import SimpleNamespace

    from dexmart_hmi.pages import MitPage

    page = MitPage(app, app)
    try:
        spins = [w for w in _all_widgets(page) if w.winfo_class() == "TSpinbox"][-5:]
        scales = [w for w in _all_widgets(page) if w.winfo_class() == "TScale"]
        assert [float(s.cget("increment")) for s in spins] == [0.001, 0.1, 1.0, 0.01, 0.01]
        assert [s.cget("format") for s in spins] == ["%.4f", "%.2f", "%.1f", "%.3f", "%.3f"]

        scales[0].tk.call(scales[0].cget("command"), "0.48684210526315796")  # a drag on the pos slider
        assert page.vars["pos"].get() == 0.487
        assert spins[0].get() == "0.487"
        scales[4].tk.call(scales[4].cget("command"), "-1.2345678")
        assert page.vars["tau"].get() == -1.23

        state = SimpleNamespace(
            pos=1.23456789,
            vel=-0.0317,
            tau=0.0088,
            error_code=0,
            error_name="ok",
            mos_temp_raw=30,
            motor_temp_raw=31,
            age=0.01,
        )
        page.motor = SimpleNamespace(state=state, watchdog_tripped=False)
        page._update_feedback()
        line = page.fb_text.get()
        assert "pos  +1.2346 rad" in line
        assert "vel  -0.03 rad/s" in line
        assert "tau  +0.009 Nm" in line
    finally:
        page.motor = None
        page.destroy()


def test_action_outcome_reports_failed_batch_rows_instead_of_ok():
    from dexmart.motor import WriteResult
    from dexmart_hmi.app import action_outcome

    assert action_outcome(None) == {"ok": True}
    assert action_outcome([WriteResult("01-01", "written", 1), WriteResult("01-02", "unchanged", 2)]) == {
        "ok": True,
        "rows": {"written": 1, "unchanged": 1},
    }
    out = action_outcome(
        [
            WriteResult("01-01", "written", 1),
            WriteResult("01-02", "failed", 2, "abort"),
            WriteResult("01-03", "not_run", 3),
        ]
    )
    assert out == {"ok": False, "rows": {"written": 1, "failed": 1, "not_run": 1}, "failed": "01-02: abort"}


def test_mit_window_checks_by_itself_and_sends_only_after_enable(app, monkeypatch):
    from dexmart import mit as mit_codec

    warnings = []
    monkeypatch.setattr("tkinter.messagebox.showwarning", lambda *a, **k: warnings.append(a))
    monkeypatch.setattr(app, "confirm", lambda *a, **k: True)
    _connect(app)
    page = app.mit.page
    drive = _drive(app)
    _pump(app, 0.5)
    assert app.motor.limits is None  # hidden window: no check
    app.open_mit()
    _until(app, lambda: page.ready_text.cget("text").startswith("就緒"))
    assert "disabled" in page.once_btn.state() and "disabled" in page.stream_btn.state()
    page.send_once()
    page.toggle_stream()
    _pump(app, 0.3)
    commands = [f for f in drive.mit_frames if f[:7] != mit_codec.COMMAND_PREFIX]
    assert len(warnings) == 2 and commands == [] and not drive.enabled  # nothing sent without Enable
    page.enable()
    _until(app, lambda: page.can_send() and page.streamer is not None and page.streamer.running)
    _until(app, lambda: page.ready_text.cget("text").startswith("運轉中"))
    page.disable()
    _pump(app, 0.3)
    assert not page.can_send() and not drive.enabled
    app.mit._close()
    assert not page.visible


def test_mit_esc_while_the_enable_confirm_is_open_starts_nothing(app, monkeypatch):
    def esc_then_yes(*_a, **_k):  # Esc is the emergency stop in dialogs too
        app.emergency_stop()
        return True

    monkeypatch.setattr(app, "confirm", esc_then_yes)
    _connect(app)
    page = app.mit.page
    drive = _drive(app)
    app.open_mit()
    _until(app, lambda: page.ready_text.cget("text").startswith("就緒"))
    page.enable()
    _pump(app, 0.5)
    assert not drive.enabled and not page.active()


def test_mit_disable_while_the_stream_is_starting_sends_fd_at_once(app, monkeypatch):
    errors = []
    monkeypatch.setattr(app, "confirm", lambda *a, **k: True)
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda *a, **k: errors.append(a))
    _connect(app)
    page = app.mit.page
    drive = _drive(app)
    app.motor.set_watchdog(None)  # the FD counted below comes from the Disable, not from a watchdog
    app.open_mit()
    _until(app, lambda: page.ready_text.cget("text").startswith("就緒"))
    entered, proceed = _gate_mit_start(monkeypatch)
    try:
        page.enable()
        _until(app, entered.is_set)  # FC sent; the streamer is inside Thread.start()
        streamer = page.streamer
        before = _fd_count(drive)
        page.disable()
        assert _fd_count(drive) > before and not drive.enabled  # FD from the Tk thread
    finally:
        proceed.set()
    _until(app, lambda: not page._enabling)
    _pump(app, 0.3)
    assert streamer is not None and streamer.sent == 0
    assert not drive.enabled and not page.active() and not _hmi_mit_threads() and errors == []


def test_mit_window_shows_why_it_is_not_ready(app):
    _connect(app)
    _drive(app).ram[(1, 11)] = 5  # CiA 402, not MIT
    page = app.mit.page
    app.open_mit()
    _until(app, lambda: page.ready_text.cget("text").startswith("未就緒"))
    assert "01-11" in page.ready_text.cget("text")
    app.mit._close()


def test_keypad_bit_row_follows_the_value_and_respects_the_mask(app):
    from dexmart_hmi.pages import CalcDialog

    _connect(app)
    m = app.motor
    params = app.pages["params"]
    _until(app, lambda: params.values.get("eep", {}).get("05-30") is not None, 10.0)
    d = CalcDialog(app, "05-30", {"eep": 5, "ram": 1})
    try:
        assert d.display.get() == "5" and d.hex_text.cget("text") == "0x0005"
        assert [v.get() for v in d.bits[:4]] == [1, 0, 1, 0]
        mask = m.catalog["05-30"].writable_mask
        assert len(d.bit_labels) == 16
        assert sorted(b for b, c in d.bit_labels.items() if c.cget("cursor") == "hand2") == [
            b for b in range(16) if mask >> b & 1
        ]
        assert str(d.bit_labels[0].cget("text")) == "1"
        d.bit_labels[0].event_generate("<Button-1>")  # click flips the digit and the number at once
        assert d.display.get() == "4" and str(d.bit_labels[0].cget("text")) == "0"
        d._key("7")  # after a bit toggle digits append
        assert d.display.get() == "47"
        d.target.set("ram")
        d._target_picked()
        assert d.display.get() == "1"
        d._key("3")  # the first digit replaces the shown value
        assert d.display.get() == "3" and [v.get() for v in d.bits[:2]] == [1, 1]
    finally:
        d.destroy()


def test_keypad_has_no_bit_row_for_an_enum_row(app):
    from dexmart_hmi.pages import CalcDialog

    _connect(app)
    d = CalcDialog(app, "01-11", {"eep": 6, "ram": 6})
    try:
        assert d.bits == [] and d.display.get() == "6"
    finally:
        d.destroy()


def test_keypad_numbers_each_bit_above_its_cell(app):
    """User 2026-11-30: without numbers, editing bit 1 meant counting cells from the right."""
    from dexmart_hmi.pages import CalcDialog

    _connect(app)
    d = CalcDialog(app, "05-30", {"eep": 5, "ram": 1})
    try:
        assert sorted(d.bit_numbers) == list(range(16))
        for b, number in d.bit_numbers.items():
            cell = d.bit_labels[b].grid_info()
            above = number.grid_info()
            assert str(number.cget("text")) == str(b)
            assert above["column"] == cell["column"] and above["row"] < cell["row"]
        columns = [int(d.bit_numbers[b].grid_info()["column"]) for b in range(15, -1, -1)]
        assert columns == sorted(columns)  # bit 15 on the left, bit 0 on the right
    finally:
        d.destroy()


def test_keypad_limit_tables_are_writable_at_level_3_only(app):
    from dexmart_hmi.pages import CalcDialog

    _connect(app)
    d = CalcDialog(app, "03-05", {"eep": 100, "ram": 100, "default": 100, "max": 1000, "min": 0})
    try:
        states = {k: str(b.cget("state")) for k, b in d.target_buttons.items()}
        assert states == {
            "eep": "normal",
            "default": "disabled",
            "max": "disabled",
            "min": "disabled",
            "ram": "normal",
        }
    finally:
        d.destroy()
    app.access_level = 3
    d = CalcDialog(app, "03-05", {"eep": 100, "ram": 100, "default": 100, "max": 1000, "min": 0})
    try:
        assert {str(b.cget("state")) for b in d.target_buttons.values()} == {"normal"}
    finally:
        d.destroy()


def test_keypad_click_on_a_value_puts_it_in_the_display(app):
    """A_HMI Pa_Modifier LB_Pa_*_Click: the number goes into the display; the target stays, OK still writes."""
    from dexmart_hmi.pages import CalcDialog

    _connect(app)
    d = CalcDialog(app, "03-05", {"eep": 100, "ram": 100, "default": 50, "max": 1000, "min": 0})
    try:
        d.update()
        d.value_labels["max"].event_generate("<Button-1>")
        assert d.display.get() == "1000" and d.target.get() == "eep"
        d.value_labels["default"].event_generate("<Button-1>")
        assert d.display.get() == "50"
        d._key("7")
        assert d.display.get() == "7"
    finally:
        d.destroy()
    d = CalcDialog(app, "03-05", {"eep": 100, "ram": 100})
    try:
        d.update()
        d.value_labels["max"].event_generate("<Button-1>")
        assert d.display.get() == "100"
    finally:
        d.destroy()


def test_limit_table_write_asks_first_and_reads_back(app, monkeypatch):
    from dexmart_hmi.pages import CalcDialog

    _connect(app)
    app.access_level = 3
    drive, asked, answer, written = _drive(app), [], [False], []
    monkeypatch.setattr(
        "tkinter.messagebox.askyesno", lambda title, text, **k: asked.append(text) or answer[0]
    )
    old = drive.max[(3, 5)]
    values = {"eep": 100, "ram": 100, "default": 100, "max": old, "min": 0}
    d = CalcDialog(app, "03-05", values, lambda *result: written.append(result))
    d.target.set("max")
    d._target_picked()
    d.display.set("900")
    d._ok()
    _pump(app, 0.5)
    assert "Node 6" in asked[0] and f"{old} → 900" in asked[0]
    assert drive.max[(3, 5)] == old and d.winfo_exists()  # No: nothing written, the keypad stays open
    answer[0] = True
    d._ok()
    _until(app, lambda: written, 30.0)
    assert written == [("03-05", "max", 900)] and drive.max[(3, 5)] == 900  # the value read back
    assert app.calc_target == "eep"  # the next keypad does not start on a limit table


def _table_keypad(app, monkeypatch, pid):
    """A level-3 keypad on pid's Max table, opened with the drive's values; returns
    (dialog, drive, asked texts, error boxes)."""
    from dexmart_hmi.pages import CalcDialog

    _connect(app)
    app.access_level = 3
    drive, asked, errors = _drive(app), [], []
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda title, text, **k: asked.append(text) or True)
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda title, text, **k: errors.append(text))
    key = tuple(int(x) for x in pid.split("-"))
    values = {t: getattr(drive, t)[key] for t in ("eep", "ram", "default", "max", "min")}
    d = CalcDialog(app, pid, values)
    d.target.set("max")
    d._target_picked()
    return d, drive, asked, errors


def test_limit_table_write_keeps_an_enum_row_inside_the_files_range(app, monkeypatch):
    """OMS2 01-11: file Max 5, MIT enum member 6: a Max-table 6 is refused before the confirm box."""
    d, drive, asked, errors = _table_keypad(app, monkeypatch, "01-11")
    try:
        d.display.set("6")
        d._ok()
        _pump(app, 0.3)
        assert asked == [] and errors and "0..5" in errors[0] and drive.max[(1, 11)] == 0xFFFF
    finally:
        d.destroy()


def test_limit_table_write_is_refused_when_the_table_changed_behind_the_confirm_box(app, monkeypatch):
    d, drive, asked, errors = _table_keypad(app, monkeypatch, "03-05")
    shown = drive.max[(3, 5)]

    def changed_meanwhile(title, text, **k):
        asked.append(text)
        drive.max[(3, 5)] = 950  # another tool wrote Max while the box was open
        return True

    monkeypatch.setattr("tkinter.messagebox.askyesno", changed_meanwhile)
    d.display.set("900")
    d._ok()
    _until(app, lambda: errors, 30.0)
    assert f"{shown} → 900" in asked[0] and "950" in errors[0] and drive.max[(3, 5)] == 950


def test_a_refused_limit_table_write_shows_the_tables_the_drive_holds(app, monkeypatch):
    """Codex 2026-11-30: after a compare-and-set refusal the page kept the stale Max, so a retry was refused
    again. The page and the next keypad show what the drive holds, and the retry goes through."""
    from dexmart_hmi.pages import CalcDialog

    _connect(app)
    app.access_level = 3
    params, drive, errors = app.pages["params"], _drive(app), []
    _until(app, lambda: params.values.get("max", {}).get("03-05") == drive.max[(3, 5)], 10.0)
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda title, text, **k: errors.append(text))

    def changed_meanwhile(title, text, **k):
        drive.max[(3, 5)], drive.min[(3, 5)] = 950, 10  # another tool wrote both while the box was open
        return True

    monkeypatch.setattr("tkinter.messagebox.askyesno", changed_meanwhile)

    def keypad():
        params.edit("03-05")
        d = next(w for w in app.winfo_children() if isinstance(w, CalcDialog))
        d.target.set("max")
        d._target_picked()
        return d

    d = keypad()
    d.display.set("900")
    d._ok()
    _until(app, lambda: errors, 30.0)
    _until(app, lambda: params.values["max"]["03-05"] == 950 and params.values["min"]["03-05"] == 10, 10.0)
    assert str(params.tree.set("03-05", "max")) == "950"
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda title, text, **k: True)
    d = keypad()
    assert d.display.get() == "950"
    d.display.set("900")
    d._ok()
    _until(app, lambda: drive.max[(3, 5)] == 900, 30.0)
    assert len(errors) == 1


def test_limit_table_write_with_a_failed_read_back_says_written(app, monkeypatch):
    from dexmart.errors import SdoTimeoutError

    d, drive, asked, errors = _table_keypad(app, monkeypatch, "03-05")
    m = app.motor
    download, read_u16, downloaded = m._download, m._sdo.read_u16, []

    def acked(*args, **kwargs):
        download(*args, **kwargs)
        downloaded.append(True)

    def read(index, sub):
        if len(downloaded) == 1:  # the first read after the download: the read-back
            downloaded.append(True)
            raise SdoTimeoutError("no reply")
        return read_u16(index, sub)

    monkeypatch.setattr(m, "_download", acked)
    monkeypatch.setattr(m._sdo, "read_u16", read)
    d.display.set("900")
    d._ok()
    _until(app, lambda: "03-05" in str(app.status_label.cget("text")), 30.0)
    assert errors == [] and drive.max[(3, 5)] == 900
    assert "已寫入，但讀回失敗" in str(app.status_label.cget("text"))


def test_params_page_offline_view_shows_a_file_and_hides_when_connected(app):
    params = app.pages["params"]
    labels = params.offline_box.cget("values")
    assert labels and params.offline_box.get() in labels
    assert params.offline_bar.winfo_manager() == "pack"
    pid = next(iter(sorted(params.offline_catalog)))
    row = params.tree.item(pid, "values")
    e = params.offline_catalog[pid]
    assert row[3:] == ("？",) * 5
    params.tree.selection_set(pid)
    _pump(app, 0.1)
    assert e.name in params.desc.cget("text")
    assert app.settings["offline_file"] == params.offline_box.get()

    _connect(app)
    _until(app, lambda: params.offline_bar.winfo_manager() == "")
    assert params.tree.item(pid, "values")[3] != "？"
    app.disconnect()
    _until(app, lambda: params.offline_bar.winfo_manager() == "pack")
    assert params.tree.item(pid, "values")[3:] == ("？",) * 5


def test_params_page_offline_rows_show_question_marks_in_every_value_column(app):
    params = app.pages["params"]
    rows = [p for p in params.tree.get_children() if p in params.offline_catalog]
    assert rows
    assert all(params.tree.item(p, "values")[3:] == ("？",) * 5 for p in rows)
    _connect(app)
    _until(app, lambda: params.offline_bar.winfo_manager() == "")
    pid = next(p for p in params.tree.get_children() if p in params.offline_catalog)
    _until(app, lambda: not {"", "？"} & set(params.tree.item(pid, "values")[3:]))


def test_file_window_offline_names_rows_from_the_offline_file(app):
    from pathlib import Path

    from dexmart.snapshot import load_pelb
    from dexmart_hmi.pages import FileWindow

    path = Path(__file__).parent / "data" / "106.PELB"
    win = FileWindow(app, str(path), load_pelb(path))
    catalog = app.pages["params"].offline_catalog
    pid = next(p for p in sorted(catalog) if win.tree.exists(p))
    assert win.tree.item(pid, "values")[2] == catalog[pid].name
    win.destroy()


def test_wrap_width_follows_the_font_and_tool_windows_grow_to_their_content(app):
    from tkinter import font as tkfont

    from dexmart_hmi import theme

    f = tkfont.nametofont("TkDefaultFont")
    size = f.cget("size")
    small = theme.em(10)
    try:
        f.configure(size=size * 2)
        assert theme.em(10) > small * 1.5
        app.open_cia402()  # with the doubled font the content is wider than the 1100 px default
        _pump(app, 0.2)
        width = int(app.cia402.geometry().split("x")[0])
        assert width > 1100  # grown past the default to the content at show time
    finally:
        f.configure(size=size)
        app.cia402._close()


def _diag_refresh(app, until):
    diag = app.pages["diag"]
    _until(app, lambda: not diag._pending)
    diag.refresh()
    _until(app, lambda: not diag._pending and until(diag.rows), 10.0)
    return diag


def test_diagnosis_hides_status_rows_and_shows_io_state_with_the_function(app):
    """A_HMI: Hide rows are not listed; an IOFunction row shows ON/OFF and its function code and name."""
    _connect(app)
    drive = _drive(app)
    drive.od[(0x3046, 6)] = 0b10  # 4605h, X status: bit 1 (STO2) on
    drive.ram[(6, 1)], drive.ram[(6, 2)] = 23, 24  # 4200h / 4201h: the STO1 / STO2 function codes
    diag = _diag_refresh(app, lambda rows: "Diag17" in rows and rows["Diag17"].state)
    assert not diag.tree.exists("Diag15") and not diag.tree.exists("Diag18")
    assert "Diag15" not in diag.rows and "Diag18" not in diag.rows
    assert diag.tree.set("Diag16", "value") == "OFF  23: STO1"
    assert diag.tree.set("Diag17", "value") == "ON  24: STO2"
    assert diag.tree.set("Diag23", "value").startswith("OFF  ")
    diag.tree.delete(*diag.tree.get_children())
    diag.show_unknown()
    assert diag.tree.exists("Diag16") and not diag.tree.exists("Diag15")


def _show_diag(app):
    app.deiconify()
    app.notebook.select(app.pages["diag"])
    diag = _diag_refresh(app, lambda rows: "Diag17" in rows)
    diag.tree.see("Diag17")
    app.update()
    diag.state_cells.sync()
    return diag


def test_diagnosis_only_the_io_state_cell_is_green_when_on_and_red_when_off_in_bold(app):
    from tkinter import font as tkfont

    from dexmart_hmi import theme

    _connect(app)
    _drive(app).od[(0x3046, 6)] = 0b10  # Diag17 (STO2) on, Diag16 (STO1) off
    diag = _show_diag(app)
    _until(app, lambda: (diag.refresh(), diag.state_cells.colours.get("Diag17") == theme.OK)[1])
    for iid in diag.tree.get_children():
        assert not {"io_on", "io_off"} & set(diag.tree.item(iid, "tags"))  # no row-wide colour
    assert "link" in diag.tree.item("Diag17", "tags")  # the other cells keep the row's own colour
    colours = diag.state_cells.colours
    assert (colours["Diag16"], colours["Diag17"]) == (theme.DANGER, theme.OK)
    assert "Diag03" not in colours  # a measured value has no state
    diag.state_cells.sync()
    label = diag.state_cells.labels["Diag17"]
    assert label.winfo_manager() == "place" and str(label.cget("fg")) == theme.OK
    assert label.cget("text") == diag.tree.set("Diag17", "value")
    assert label.cget("text").startswith("ON  ")
    assert tkfont.Font(font=label.cget("font")).actual("weight") == "bold"
    _drive(app).od[(0x3046, 6)] = 0
    _until(app, lambda: (diag.refresh(), diag.state_cells.colours.get("Diag17") == theme.DANGER)[1])


def test_the_painted_state_cell_follows_the_selection(app):
    from dexmart_hmi import theme

    _connect(app)
    diag = _show_diag(app)
    label = diag.state_cells.labels["Diag17"]
    assert str(label.cget("bg")) in (theme.BG, theme.STRIPE)
    diag.tree.selection_set("Diag17")
    diag.state_cells.sync()
    assert str(label.cget("bg")) == theme.ACCENT and str(label.cget("fg")) == theme.ON_ACCENT


def test_a_click_on_the_painted_state_cell_selects_its_row(app):
    _connect(app)
    diag = _show_diag(app)
    label = diag.state_cells.labels["Diag17"]
    assert label.winfo_manager() == "place"
    label.event_generate("<Button-1>", x=5, y=5)
    app.update()
    assert diag.tree.selection() == ("Diag17",)


_SHIFT, _CONTROL = 0x1, 0x4


def _mouse_click(row, state=0, button=1):
    return [
        (f"<ButtonPress-{button}>", row, {"state": state}),
        (f"<ButtonRelease-{button}>", row, {"state": state}),
    ]


def _painted_and_plain(app, monkeypatch, steps):
    """What the diagnosis table shows after the same mouse events on IO state cells: first through the painted
    cells, then on the same Treeview with nothing painted. steps: (sequence, row number, event options), plus
    a column name for a step on a cell that is never painted; a "time" option is the step's ms since the first.
    Returns (selection, focus row, xview, yview) three times: painted, plain, and before any event."""
    _connect(app)
    app.geometry("700x420")  # smaller than the table: both scrollbars have somewhere to go
    diag = _show_diag(app)
    monkeypatch.setattr(diag, "refresh", lambda *a, **k: None)
    tree, cells = diag.tree, diag.state_cells
    listed = tree.get_children()
    tree.yview_moveto(min(listed.index(i) for i in cells.colours) / len(listed))  # the IO rows from the top
    app.update()
    cells.sync()
    top = tree.yview()[0]
    rows = [i for i in tree.get_children() if i in cells.labels and tree.bbox(i, "value")][:3]
    assert len(rows) == 3 and tree.xview()[1] < 1 and top > 0
    starts = iter(range(10_000, 10**9, 100_000))  # each run on its own stretch of the clock

    def shown():
        return tree.selection(), tree.focus(), tree.xview(), tree.yview()

    def run(target):
        tree.selection_set(())
        tree.focus("")
        tree.xview_moveto(0)
        tree.yview_moveto(top)
        app.update()
        cells.sync()
        before = shown()
        start = next(starts)
        for i, (sequence, n, options, *column) in enumerate(steps):
            widget, x, y = target(rows[n], *column)
            at = start + options.get("time", i * 1_000)  # a second apart: no double click unless asked for
            widget.event_generate(sequence, x=x + 5, y=y + 5, **{**options, "time": at})
            app.update()
        return shown(), before

    def cell(row, column="value"):
        return tree, *tree.bbox(row, column)[:2]

    painted, before = run(lambda row, column=None: cell(row, column) if column else (cells.labels[row], 0, 0))
    monkeypatch.setattr(cells, "paint", lambda *a: None)
    cells.clear()
    cells.sync()
    assert not cells.labels
    plain, same_start = run(cell)
    assert same_start == before
    return painted, plain, before


def test_shift_clicks_on_painted_state_cells_select_what_they_select_on_a_plain_table(app, monkeypatch):
    steps = _mouse_click(0) + _mouse_click(2, _SHIFT) + _mouse_click(1, _SHIFT)
    painted, plain, _before = _painted_and_plain(app, monkeypatch, steps)
    assert painted == plain and len(plain[0]) == 2  # rows A to B: the range still starts at A


def test_a_control_click_on_a_painted_state_cell_keeps_the_plain_tables_range_start(app, monkeypatch):
    steps = _mouse_click(0) + _mouse_click(2, _CONTROL) + _mouse_click(1, _SHIFT)
    painted, plain, _before = _painted_and_plain(app, monkeypatch, steps)
    assert painted == plain and len(plain[0]) == 2


def test_a_click_on_another_row_between_two_on_a_painted_state_cell_makes_no_double_click(app, monkeypatch):
    def click(row, ms, *column):
        return [
            ("<ButtonPress-1>", row, {"time": ms}, *column),
            ("<ButtonRelease-1>", row, {"time": ms + 50}, *column),
        ]

    steps = click(0, 0) + click(2, 150, "name") + click(0, 300)  # all within Tk's double-click time
    painted, plain, _before = _painted_and_plain(app, monkeypatch, steps)
    assert painted == plain and plain[0] == (plain[1],)  # the last click selected its own row


@pytest.mark.parametrize(
    ("steps", "axis"),
    [  # up the rows without a modifier, to the right with Shift: the table has room both ways
        ([("<MouseWheel>", 0, {"delta": 120})], 3),
        ([("<MouseWheel>", 0, {"delta": -120, "state": _SHIFT})], 2),
        (_mouse_click(0, button=4), 3),  # the wheel on X11
        (_mouse_click(0, _SHIFT, button=5), 2),
    ],
)
def test_the_wheel_over_a_painted_state_cell_scrolls_as_over_a_plain_cell(app, monkeypatch, steps, axis):
    painted, plain, before = _painted_and_plain(app, monkeypatch, steps)
    assert painted == plain and plain[axis] != before[axis]


def test_closing_a_detached_diagnosis_window_leaves_no_idle_call_to_a_dead_table(multi):
    multi.open_axis_monitor(7, "diag")
    window = multi.axis_windows[(7, "diag")]
    _until(multi, lambda: window.page.state_cells.colours)
    errors = []
    multi.tk.createcommand("bgerror", lambda *message: errors.append(message))
    window.close()
    multi.update()
    assert errors == []


@pytest.mark.parametrize("left", [0, 4])  # the first press on the cell, or 4 px to the left: beside the Label
def test_a_double_click_on_the_painted_state_cell_does_what_one_on_the_tree_cell_does(app, monkeypatch, left):
    _connect(app)
    diag = _show_diag(app)
    shown = []
    monkeypatch.setattr(app, "info", lambda *a, **k: shown.append(a))
    monkeypatch.setattr(app.pages["params"], "edit", lambda pid: shown.append(pid))
    label = diag.state_cells.labels["Diag17"]
    x, y = label.winfo_x() + 2, label.winfo_y() + 5
    for dx in (left, 0):  # two quick presses make Tk's own <Double-1>
        diag.tree.event_generate("<Button-1>", x=x - dx, y=y, time=1000)
    app.update()
    via_tree = list(shown)
    assert via_tree  # an IO row is no editable value: the same hint box as for any measured row
    shown.clear()
    diag.tree.selection_remove("Diag17")
    diag.tree.see("Diag17")  # the first double click left the row out of sight: its label was unmapped
    app.update()
    diag.state_cells.sync()
    assert label.winfo_ismapped()
    beside = (diag.tree, label.winfo_x() + 2 - left, label.winfo_y() + 5)
    for widget, at_x, at_y in (beside if left else (label, 2, 5), (label, 2, 5)):
        widget.event_generate("<Button-1>", x=at_x, y=at_y, time=5000)
    app.update()
    assert shown == via_tree and diag.tree.selection() == ("Diag17",)


def test_a_replayed_press_after_a_key_move_never_edits_the_selected_row(app, monkeypatch):
    _connect(app)
    diag = _show_diag(app)
    tree = diag.tree
    shown = []
    monkeypatch.setattr(app, "info", lambda title, *a, **k: shown.append(title))
    monkeypatch.setattr(app.pages["params"], "edit", lambda pid: shown.append(pid))
    label = diag.state_cells.labels["Diag16"]
    other = tree.next("Diag16")
    assert other == "Diag17"
    names = {diag.rows[other].name, diag._param_id(diag.rows[other])}
    tree.focus_force()
    app.update()
    tree.event_generate("<Button-1>", x=label.winfo_x() - 2, y=label.winfo_y() + 5, time=1000)
    tree.event_generate("<ButtonRelease-1>", x=label.winfo_x() - 2, y=label.winfo_y() + 5, time=1020)
    tree.event_generate("<Down>")
    app.update()
    assert tree.selection() == (other,)
    label.event_generate("<Button-1>", x=2, y=5, time=1100)
    app.update()
    assert not names & set(shown)


def test_a_monitor_window_opened_after_a_page_change_starts_on_that_page(multi, monkeypatch):
    monkeypatch.setattr(multi, "confirm", lambda *a, **k: True)
    multi.controller.motors[7].dynamic_page = 1
    multi.open_axis_monitor(7)
    page = multi.axis_windows[7].page
    assert page.page.get() == "Page1"


def _io_state_colours(diag):
    return {k: diag.state_cells.colours.get(k) for k in ("Diag16", "Diag17")}


def test_diagnosis_unknown_io_rows_carry_no_state_colour_after_disconnect(app):
    from dexmart_hmi import theme

    _connect(app)
    _drive(app).od[(0x3046, 6)] = 0b10
    diag = _diag_refresh(app, lambda rows: "Diag17" in rows and rows["Diag17"].state)
    assert _io_state_colours(diag) == {"Diag16": theme.DANGER, "Diag17": theme.OK}
    app.disconnect()
    assert diag.tree.set("Diag17", "value") == "？"
    assert _io_state_colours(diag) == {"Diag16": None, "Diag17": None}


def test_diagnosis_unknown_io_rows_carry_no_state_colour_after_a_failed_read(app, monkeypatch):
    from dexmart_hmi import theme

    _connect(app)
    _drive(app).od[(0x3046, 6)] = 0b10
    diag = _diag_refresh(app, lambda rows: "Diag17" in rows and rows["Diag17"].state)
    assert _io_state_colours(diag)["Diag17"] == theme.OK
    _fail_reads(app, monkeypatch, "read_diagnosis")
    _until(app, lambda: (diag.refresh(), diag.tree.set("Diag17", "value") == "？")[1])
    assert _io_state_colours(diag) == {"Diag16": None, "Diag17": None}


def test_diagnosis_io_detail_lists_the_function_codes(app):
    _connect(app)
    diag = _diag_refresh(app, lambda rows: "Diag19" in rows)
    diag.tree.selection_set("Diag19")
    diag.update()
    text = diag.desc.cget("text")
    assert diag.rows["Diag19"].functions in text and "23=STO-OUT2" in text
    diag.tree.selection_set("Diag03")
    diag.update()
    assert "STO-OUT2" not in diag.desc.cget("text")


def test_diagnosis_shows_the_io_state_output_header_spelled_right(app):
    _connect(app)
    diag = _diag_refresh(app, lambda rows: "Diag19" in rows)
    heads = [diag.tree.set(i, "name") for i in diag.tree.get_children() if i.startswith("g:")]
    assert "IO State Output" in heads and "IO State Ouput" not in heads
    diag.tree.delete(*diag.tree.get_children())
    diag.show_unknown()
    heads = [diag.tree.set(i, "name") for i in diag.tree.get_children() if i.startswith("g:")]
    assert "IO State Output" in heads and "IO State Ouput" not in heads


def test_diagnosis_rows_without_a_parameter_explain_why_instead_of_opening_the_keypad(app, monkeypatch):
    from dexmart_hmi import pages
    from dexmart_hmi.pages import CalcDialog

    _connect(app)
    diag = _diag_refresh(app, lambda rows: "Diag10" in rows)
    assert diag.tree.set("Diag10", "source") == "NA" and diag.tree.set("Diag12", "source") == "MIT_Mode"
    # a setting method past Table03's columns (OMS2MD1 V0100 has 7): the file defines no answer
    _drive(app).ram[(1, 11)], _drive(app).ram[(1, 12)] = 0, 7
    diag = _diag_refresh(app, lambda rows: rows["Diag10"].resolved is None)
    assert diag.tree.set("Diag10", "source") == "Table03" and "link" not in diag.tree.item("Diag10", "tags")
    shown = []
    monkeypatch.setattr(pages.messagebox, "showinfo", lambda title, text, **k: shown.append(text))
    for key, words in (("Diag10", "03-xx"), ("Diag03", "量測值")):
        diag.tree.selection_set(key)
        diag._edit(None)
        assert words in shown[-1]
    _pump(app, 0.2)
    assert not [w for w in app.winfo_children() if isinstance(w, CalcDialog)]


def test_diagnosis_op_data_rows_show_their_parameter_and_open_the_one_shown(app, monkeypatch):
    _connect(app)
    drive = _drive(app)
    opened = []
    monkeypatch.setattr(app.pages["params"], "edit", opened.append)
    # Speed mode (01-11 = 0), digital setting (01-12 = 1), digital number 2: Speed names 03-03
    drive.ram[(1, 11)], drive.ram[(1, 12)], drive.od[(0x3046, 3)] = 0, 1, 2
    diag = _diag_refresh(app, lambda rows: rows["Diag10"].resolved == "參數 03-03")
    assert diag.tree.set("Diag10", "source") == "參數 03-03" and "link" in diag.tree.item("Diag10", "tags")
    assert diag.tree.set("Diag11", "source") == "NA" and "link" not in diag.tree.item("Diag11", "tags")
    diag.tree.selection_set("Diag10")  # selected before the refresh: its hint must follow the new Source
    drive.od[(0x3046, 3)] = 3
    _diag_refresh(app, lambda rows: rows["Diag10"].resolved == "參數 03-04")
    diag._edit(None)
    assert opened == ["03-04"]  # the id shown now, not the one of the first refresh
    assert "無法修改" not in diag.desc.cget("text") and "03／04" not in diag.desc.cget("text")
    drive.ram[(1, 12)] = 0  # Table05: Speed is the Analog X column
    _diag_refresh(app, lambda rows: rows["Diag10"].resolved == "Analog X")
    assert "link" not in diag.tree.item("Diag10", "tags")
    assert "量測值" in diag.desc.cget("text")


def test_diagnosis_row_resolved_to_a_parameter_the_catalog_lacks_keeps_the_hint(app, monkeypatch):
    from dexmart_hmi import pages

    _connect(app)
    monkeypatch.delitem(app.motor.catalog, "03-09")
    opened, shown = [], []
    monkeypatch.setattr(app.pages["params"], "edit", opened.append)
    monkeypatch.setattr(pages.messagebox, "showinfo", lambda title, text, **k: shown.append(text))
    _drive(app).ram[(1, 11)] = 0
    diag = _diag_refresh(app, lambda rows: rows["Diag14"].resolved == "參數 03-09")  # Torque, number 0
    assert "link" not in diag.tree.item("Diag14", "tags")
    diag.tree.selection_set("Diag14")
    diag._edit(None)
    assert not opened and "03-xx" in shown[-1]


def test_diagnosis_row_resolved_to_a_reserved_parameter_keeps_the_hint(app, monkeypatch):
    from dexmart_hmi import pages

    _connect(app)
    drive = _drive(app)
    opened, shown = [], []
    monkeypatch.setattr(app.pages["params"], "edit", opened.append)
    monkeypatch.setattr(pages.messagebox, "showinfo", lambda title, text, **k: shown.append(text))
    # OMS2MD1 V0100: digital number 5 names 03-18, which the .mdi2 marks reserved (range 0..0)
    drive.ram[(1, 11)], drive.ram[(1, 12)], drive.od[(0x3046, 3)] = 0, 1, 5
    diag = _diag_refresh(app, lambda rows: rows["Diag10"].resolved == "參數 03-18")
    assert diag.tree.set("Diag10", "source") == "參數 03-18" and "link" not in diag.tree.item(
        "Diag10", "tags"
    )
    diag.tree.selection_set("Diag10")
    diag._edit(None)
    assert not opened and "03-xx" in shown[-1]


def test_diagnosis_failed_read_drops_the_resolved_link(app, monkeypatch):
    from dexmart_hmi import pages

    _connect(app)
    drive = _drive(app)
    opened, shown = [], []
    monkeypatch.setattr(app.pages["params"], "edit", opened.append)
    monkeypatch.setattr(pages.messagebox, "showinfo", lambda title, text, **k: shown.append(text))
    drive.ram[(1, 11)], drive.ram[(1, 12)], drive.od[(0x3046, 3)] = 0, 1, 2
    diag = _diag_refresh(app, lambda rows: rows["Diag10"].resolved == "參數 03-03")

    def fail():
        raise TimeoutError("no answer")

    monkeypatch.setattr(app.motor, "read_diagnosis", fail)
    diag.refresh()
    _until(app, lambda: diag.rows["Diag10"].resolved is None, 10.0)
    assert diag.tree.set("Diag10", "source") == "Table03" and "link" not in diag.tree.item("Diag10", "tags")
    diag.tree.selection_set("Diag10")
    diag._edit(None)
    assert not opened and "03-xx" in shown[-1]


def _values(page, column):
    return {
        iid: page.tree.set(iid, column)
        for iid in page.tree.get_children()
        if iid != "no-ddi2" and not iid.startswith("g:")
    }


def _fail_reads(app, monkeypatch, name):
    def fail(*a, **k):
        raise TimeoutError("no answer")

    monkeypatch.setattr(app.motor, name, fail)


def test_monitor_values_show_a_question_mark_after_a_failed_read_until_one_succeeds(app, monkeypatch):
    _connect(app)
    monitor = app.pages["monitor"]
    _until(app, lambda: monitor.tree.exists("Data01") and not monitor._pending)
    before = _values(monitor, "value")
    assert before and "？" not in before.values()
    names = {iid: monitor.tree.set(iid, "name") for iid in before}
    real = app.motor.read_monitor
    _fail_reads(app, monkeypatch, "read_monitor")
    monitor.refresh()
    _until(app, lambda: not monitor._pending and set(_values(monitor, "value").values()) == {"？"})
    assert {iid: monitor.tree.set(iid, "name") for iid in before} == names
    monkeypatch.setattr(app.motor, "read_monitor", real)
    monitor._backoff = 0
    monitor.refresh()
    _until(app, lambda: not monitor._pending and "？" not in _values(monitor, "value").values())


def test_monitor_values_show_a_question_mark_after_disconnect_and_axis_window_too(multi):
    multi.open_axis_monitor(7)
    _pump(multi, 1.0)
    window = multi.axis_windows[7]
    page = window.page
    _until(multi, lambda: page.tree.exists("Data01"))
    keys = list(_values(page, "value"))
    names = {iid: page.tree.set(iid, "name") for iid in keys}
    page.on_disconnected()
    assert set(_values(page, "value").values()) == {"？"}
    assert {iid: page.tree.set(iid, "name") for iid in keys} == names
    monitor = multi.pages["monitor"]
    _until(multi, lambda: monitor.tree.exists("Data01") and not monitor._pending)
    rows = list(_values(monitor, "value"))
    multi.disconnect()
    _pump(multi, 0.5)
    assert rows and set(_values(monitor, "value").values()) == {"？"}


def test_monitor_chart_and_logger_never_get_a_question_mark(app, monkeypatch, tmp_path):
    _connect(app)
    monitor = app.pages["monitor"]
    _until(app, lambda: monitor.tree.exists("Data01") and not monitor._pending)
    monitor.tree.selection_set("Data01")
    monitor._open_chart(None)
    log = tmp_path / "log.txt"
    monkeypatch.setattr("tkinter.filedialog.asksaveasfilename", lambda **k: str(log))
    monitor.toggle_logger()
    _until(app, lambda: monitor._log_rows >= 1)
    _fail_reads(app, monkeypatch, "read_monitor")
    _until(app, lambda: not monitor._pending)
    rows, points = monitor._log_rows, list(monitor.charts["Data01"].data)
    monitor.refresh()
    _until(app, lambda: not monitor._pending and monitor.tree.set("Data01", "value") == "？")
    assert monitor._log_rows == rows and list(monitor.charts["Data01"].data) == points
    monitor._stop_logger()
    assert "？" not in log.read_text()


def test_logger_file_starts_with_the_column_names(app, monkeypatch, tmp_path):
    """A_HMI writes a title line first. A source change stops the logger, so one file has one set of columns."""
    _connect(app)
    monitor = app.pages["monitor"]
    _until(app, lambda: monitor.tree.exists("Data01") and not monitor._pending)
    names = {key: r.name for key, r in monitor.readings.items()}
    log = tmp_path / "log.txt"
    monkeypatch.setattr("tkinter.filedialog.asksaveasfilename", lambda **k: str(log))
    for _file in range(2):
        monitor.toggle_logger()
        _until(app, lambda: monitor._log_rows >= 2)
        monitor._stop_logger()
        lines = [line.split("\t") for line in log.read_text(encoding="utf-8").splitlines()]
        assert lines[0] == ["Date", "Time", *(f"{key} {name}" for key, name in names.items())]
        assert len(lines) >= 3 and all(len(line) == len(lines[0]) for line in lines[1:])
        assert not any(line[0] == "Date" for line in lines[1:])


def test_logger_started_before_the_first_reading_still_has_every_column(app, monkeypatch, tmp_path):
    _connect(app)
    monitor = app.pages["monitor"]
    _until(app, lambda: monitor.tree.exists("Data01") and not monitor._pending)
    monitor.readings = {}
    log = tmp_path / "log.txt"
    monkeypatch.setattr("tkinter.filedialog.asksaveasfilename", lambda **k: str(log))
    monitor.toggle_logger()
    _until(app, lambda: monitor._log_rows >= 1)
    monitor._stop_logger()
    lines = [line.split("\t") for line in log.read_text(encoding="utf-8").splitlines()]
    assert len(lines[0]) > 2 and all(len(line) == len(lines[0]) for line in lines[1:])


def test_diagnosis_values_show_a_question_mark_after_a_failed_read_and_after_disconnect(app, monkeypatch):
    _connect(app)
    diag = _diag_refresh(app, lambda rows: len(rows) > 2)
    assert "？" not in _values(diag, "value").values()
    shown = {iid: diag.tree.set(iid, "source") for iid in _values(diag, "value")}
    real = app.motor.read_diagnosis
    _fail_reads(app, monkeypatch, "read_diagnosis")
    diag.refresh()
    _until(app, lambda: not diag._pending and set(_values(diag, "value").values()) == {"？"})
    assert set(shown) == set(_values(diag, "value"))
    monkeypatch.setattr(app.motor, "read_diagnosis", real)
    diag.refresh()
    _until(app, lambda: not diag._pending and "？" not in _values(diag, "value").values())
    app.disconnect()
    _pump(app, 0.5)
    assert set(_values(diag, "value").values()) == {"？"}


def test_diagnosis_na_rows_stay_na_while_connected(app, monkeypatch):
    from dataclasses import replace

    _connect(app)
    diag = _diag_refresh(app, lambda rows: len(rows) > 2)
    real = app.motor.read_diagnosis
    key = next(iter(diag.rows))
    monkeypatch.setattr(
        app.motor,
        "read_diagnosis",
        lambda: [replace(r, value=None) if r.key == key else r for r in real()],
    )
    diag.refresh()
    _until(app, lambda: not diag._pending and diag.tree.set(key, "value") == "NA")
    assert "？" not in _values(diag, "value").values()


def test_marking_a_node_offline_shows_question_marks_on_its_paused_axis_windows(multi):
    multi.open_axis_monitor(7)
    multi.open_axis_monitor(7, "diag")
    monitor, diag = multi.axis_windows[7], multi.axis_windows[(7, "diag")]
    _until(multi, lambda: monitor.page.tree.exists("Data01") and not monitor.page._pending)
    monitor.page.hold.set(True)
    diag.page.refresh()
    _until(multi, lambda: diag.page.rows and not diag.page._pending)
    multi.mark_offline(7)
    assert "離線" in monitor.title() and "離線" in diag.title()
    assert set(_values(monitor.page, "value").values()) == {"？"}
    assert set(_values(diag.page, "value").values()) == {"？"}


def test_marking_the_current_axis_offline_shows_question_marks_on_its_pages(multi):
    monitor = multi.pages["monitor"]
    _until(multi, lambda: monitor.tree.exists("Data01") and not monitor._pending)
    monitor.hold.set(True)
    diag = _diag_refresh(multi, lambda rows: len(rows) > 2)
    _until(multi, lambda: not monitor._pending)
    multi.mark_offline(7)
    assert "？" not in _values(monitor, "value").values() and "？" not in _values(diag, "value").values()
    multi.mark_offline(6)
    assert set(_values(monitor, "value").values()) == {"？"}
    assert set(_values(diag, "value").values()) == {"？"}


def test_diagnosis_rows_go_with_the_tree_when_the_data_file_is_gone(app, monkeypatch):
    from dataclasses import replace

    _connect(app)
    diag = _diag_refresh(app, lambda rows: len(rows) > 2)
    monkeypatch.setattr(app.motor, "_driver", replace(app.motor.driver, has_ddi2=False))
    diag.refresh()
    assert diag.tree.get_children() == ("no-ddi2",)
    app.disconnect()
    assert app.pages["od"].motor is None


def test_a_no_data_file_row_gives_way_to_the_offline_files_rows_on_disconnect(app, monkeypatch):
    from dataclasses import replace

    _connect(app)
    monitor = app.pages["monitor"]
    diag = _diag_refresh(app, lambda rows: len(rows) > 2)
    _until(app, lambda: not monitor._pending)
    monkeypatch.setattr(app.motor, "_driver", replace(app.motor.driver, has_ddi2=False))
    diag.refresh()
    monitor.refresh()
    assert monitor.tree.get_children() == diag.tree.get_children() == ("no-ddi2",)
    app.disconnect()
    for page in (monitor, diag):
        values = _values(page, "value")
        assert values and set(values.values()) == {"？"}
        assert not page.tree.exists("no-ddi2")


def test_the_diagnosis_description_empties_for_an_offline_row(app):
    _connect(app)
    diag = _diag_refresh(app, lambda rows: len(rows) > 2)
    diag.tree.selection_set(next(iter(diag.rows)))
    diag._show_desc()
    assert diag.desc.cget("text")
    app.disconnect()
    _pick_offline_file(app, "OMS1MD1 V0100")
    diag.tree.selection_set(next(iter(_values(diag, "value"))))
    diag._show_desc()
    assert diag.desc.cget("text") == ""


def test_first_read_failing_after_connect_shows_the_rows_with_question_marks(app, monkeypatch):
    from dexmart.motor import Motor

    def fail(*a, **k):
        raise TimeoutError("no answer")

    reads = Motor.read_monitor, Motor.read_diagnosis
    monkeypatch.setattr(Motor, "read_monitor", fail)
    monkeypatch.setattr(Motor, "read_diagnosis", fail)
    _connect(app)
    monitor, diag = app.pages["monitor"], app.pages["diag"]
    items = list(monitor.items)
    keys = _listed(app.motor.driver.diagnosis)
    assert items and keys
    _until(app, lambda: list(_values(monitor, "value")) == items)
    assert set(_values(monitor, "value").values()) == {"？"}
    assert monitor.tree.set(items[0], "name") == monitor.items[items[0]].name
    _until(app, lambda: list(_values(diag, "value")) == keys)
    assert set(_values(diag, "value").values()) == {"？"}
    first = app.motor.driver.diagnosis[0]
    assert diag.tree.set(first.key, "name") == first.name and diag.tree.exists(f"g:{first.group}")
    monkeypatch.setattr(Motor, "read_monitor", reads[0])
    monkeypatch.setattr(Motor, "read_diagnosis", reads[1])
    _until(app, lambda: not monitor._pending)
    monitor._backoff = 0
    monitor.refresh()
    diag = _diag_refresh(app, lambda rows: len(rows) == len(keys))
    _until(app, lambda: not monitor._pending and "？" not in _values(monitor, "value").values())
    assert list(_values(monitor, "value")) == items
    assert "？" not in _values(diag, "value").values() and list(_values(diag, "value")) == keys


def test_the_history_list_offers_alarm_and_com_error_only(app):
    assert tuple(app.pages["monitor"].hist_box.cget("values")) == ("Alarm", "COM_Error")


def _block_diagnosis(monkeypatch):
    from dexmart.motor import Motor

    gate = threading.Event()
    real = Motor.read_diagnosis

    def slow(self):
        gate.wait(5)
        return real(self)

    monkeypatch.setattr(Motor, "read_diagnosis", slow)
    return gate


def test_diagnosis_disconnect_before_the_first_read_shows_the_rows_with_question_marks(app, monkeypatch):
    gate = _block_diagnosis(monkeypatch)
    try:
        _connect(app)
        diag = app.pages["diag"]
        _until(app, lambda: diag._pending)
        keys = _listed(app.motor.driver.diagnosis)
        assert keys and not diag.tree.get_children()
        app.disconnect()
        _pump(app, 0.2)
    finally:
        gate.set()
    assert list(_values(diag, "value")) == keys
    assert set(_values(diag, "value").values()) == {"？"}


def test_diagnosis_marked_offline_before_the_first_read_shows_question_marks(multi, monkeypatch):
    diag = multi.pages["diag"]
    _until(multi, lambda: not diag._pending)
    gate = _block_diagnosis(monkeypatch)
    try:
        multi.select_axis(7)
        _until(multi, lambda: diag._pending)
        keys = _listed(multi.motor.driver.diagnosis)
        assert keys and not diag.tree.get_children()
        multi.mark_offline(7)
        assert list(_values(diag, "value")) == keys
        assert set(_values(diag, "value").values()) == {"？"}
    finally:
        gate.set()


def _listed(diagnosis):
    """The diagnosis rows the page lists: A_HMI does not list the Hide (status) rows."""
    return [d.key for d in diagnosis if not d.hidden]


def _pick_offline_file(app, prefix):
    from dexmart.driverlist import _load

    params = app.pages["params"]
    label = next(x for x in params.offline_box.cget("values") if x.startswith(prefix))
    params.offline_box.set(label)
    params._offline_picked()
    return _load(params._offline_files[label])


def test_before_the_first_connect_monitor_and_diagnosis_list_the_offline_files_rows_with_question_marks(app):
    from dexmart.driverlist import _load

    params, monitor, diag = app.pages["params"], app.pages["monitor"], app.pages["diag"]
    shown = _load(params._offline_files[params.offline_box.get()])
    assert list(_values(diag, "value")) == _listed(shown.diagnosis)
    driver = _pick_offline_file(app, "OMS2MD1 V0101")
    items = driver.monitor["User"]
    assert list(_values(monitor, "value")) == [i.key for i in items]
    assert set(_values(monitor, "value").values()) == {"？"}
    assert monitor.tree.set(items[0].key, "name") == items[0].name
    assert list(_values(diag, "value")) == _listed(driver.diagnosis)
    assert set(_values(diag, "value").values()) == {"？"}
    assert app.controller is None


def test_monitor_source_change_while_not_connected_lists_that_sources_rows_with_question_marks(
    app, monkeypatch
):
    monkeypatch.setattr(app, "confirm", lambda *a, **k: pytest.fail("no box while not connected"))
    driver = _pick_offline_file(app, "OMS2MD1 V0101")
    monitor = app.pages["monitor"]
    dynamic, _, history = monitor.source_buttons
    monitor.history.set("Alarm")
    history.invoke()
    assert list(_values(monitor, "value")) == [i.key for i in driver.alarm_history]
    assert set(_values(monitor, "value").values()) == {"？"}
    assert monitor.page_box.cget("values") == tuple(f"Page{p}" for p in sorted(driver.dynamic) if p <= 3)
    monitor.page.set("Page1")
    dynamic.invoke()
    assert list(_values(monitor, "value")) == [i.key for i in driver.dynamic[1]]
    assert set(_values(monitor, "value").values()) == {"？"}


def test_a_dynamic_page_the_new_file_lacks_falls_back_to_its_first_page(app):
    monitor = app.pages["monitor"]
    dynamic = monitor.source_buttons[0]
    _pick_offline_file(app, "OMS2MD1 V0101")
    monitor.page.set("Page3")
    dynamic.invoke()
    driver = _pick_offline_file(app, "H06MDS1 V0100")
    assert "Page3" not in monitor.page_box.cget("values")
    dynamic.invoke()
    assert monitor.page.get() == "Page0"
    assert list(_values(monitor, "value")) == [i.key for i in driver.dynamic[0]]


def test_a_row_opens_no_chart_while_not_connected(app):
    _pick_offline_file(app, "OMS2MD1 V0101")
    monitor = app.pages["monitor"]
    monitor.tree.selection_set(monitor.tree.get_children()[0])
    monitor._open_chart(None)
    assert not monitor.charts


def test_changing_the_offline_file_changes_the_monitor_and_diagnosis_lists(app):
    monitor, diag = app.pages["monitor"], app.pages["diag"]
    _pick_offline_file(app, "OMS2MD1 V0101")
    driver = _pick_offline_file(app, "I04VDU1 V0503")
    assert monitor.user_box.cget("values") == ("Motor1", "Motor2")
    assert list(_values(monitor, "value")) == [i.key for i in driver.monitor["Motor1"]]
    assert list(_values(diag, "value")) == _listed(driver.diagnosis)
    assert set(_values(monitor, "value").values()) == set(_values(diag, "value").values()) == {"？"}


def test_offline_file_without_ddi2_keeps_the_no_data_row(app, monkeypatch):
    from dataclasses import replace

    from dexmart import driverlist

    real = driverlist._load
    monkeypatch.setattr(driverlist, "_load", lambda fs: replace(real(fs), has_ddi2=False))
    app.pages["params"]._offline_picked()
    assert app.pages["monitor"].tree.get_children() == ("no-ddi2",)
    assert app.pages["diag"].tree.get_children() == ("no-ddi2",)


def test_connecting_after_the_offline_rows_shows_only_the_drives_rows_with_real_values(app):
    _pick_offline_file(app, "I04VDU1 V0503")
    _connect(app)
    monitor = app.pages["monitor"]
    _until(app, lambda: not monitor._pending and monitor.tree.exists("Data01"))
    _until(app, lambda: not monitor._pending and "？" not in _values(monitor, "value").values())
    assert list(_values(monitor, "value")) == list(monitor.readings)
    keys = _listed(app.motor.driver.diagnosis)
    diag = _diag_refresh(app, lambda rows: len(rows) == len(keys))
    assert list(_values(diag, "value")) == keys and "？" not in _values(diag, "value").values()


def _blocked_first_call(monkeypatch, motor, name, stale):
    real = getattr(motor, name)
    gate, calls = threading.Event(), []

    def slow(*a, **k):
        calls.append(1)
        if len(calls) > 1:
            return real(*a, **k)
        gate.wait(5)
        return stale(real(*a, **k))

    monkeypatch.setattr(motor, name, slow)
    return gate, calls


def test_a_good_read_after_placeholders_drops_the_rows_it_does_not_report(app, monkeypatch):
    _connect(app)
    monitor = app.pages["monitor"]
    _until(app, lambda: monitor.tree.exists("Data01") and not monitor._pending)
    monitor.hold.set(True)
    real = app.motor.read_monitor
    _fail_reads(app, monkeypatch, "read_monitor")
    monitor._source_changed()
    monitor.refresh()
    _until(app, lambda: not monitor._pending and monitor.tree.exists("Data01"))
    assert monitor.tree.set("Data01", "value") == "？"
    monkeypatch.setattr(
        app.motor, "read_monitor", lambda **k: {key: r for key, r in real(**k).items() if key != "Data01"}
    )
    monitor.refresh()
    _until(app, lambda: not monitor._pending and "？" not in _values(monitor, "value").values())
    assert not monitor.tree.exists("Data01") and _values(monitor, "value")


def test_monitor_drops_a_read_that_finishes_after_the_source_changed(app, monkeypatch):
    _connect(app)
    monitor = app.pages["monitor"]
    _until(app, lambda: monitor.tree.exists("Data01") and not monitor._pending)
    monitor.hold.set(True)
    gate, calls = _blocked_first_call(monkeypatch, app.motor, "read_monitor", lambda r: r)
    try:
        monitor.refresh()
        _until(app, lambda: calls)
        monitor.kind.set("history")
        monitor._source_changed()
    finally:
        gate.set()
    _until(app, lambda: not monitor._pending)
    assert not monitor.tree.exists("Data01")


def test_diagnosis_drops_a_read_from_before_an_axis_switch_and_back(multi, monkeypatch):
    from dataclasses import replace

    def stale(rows):
        return [replace(r, name="STALE") for r in rows]

    diag = _diag_refresh(multi, lambda rows: len(rows) > 2)
    gate, calls = _blocked_first_call(monkeypatch, multi.motor, "read_diagnosis", stale)
    try:
        diag.refresh()
        _until(multi, lambda: calls)
        multi.select_axis(7)
        multi.select_axis(6)
    finally:
        gate.set()
    _until(multi, lambda: not diag._pending)
    _pump(multi, 0.2)
    assert "STALE" not in {diag.tree.set(iid, "name") for iid in diag.tree.get_children()}


def test_diagnosis_resolved_text_follows_the_interface_language(app):
    from dexmart import driverlist

    driverlist.set_language("EN")
    _connect(app)
    _drive(app).ram[(1, 11)] = 0
    diag = _diag_refresh(app, lambda rows: rows["Diag14"].resolved is not None)
    assert diag.tree.set("Diag14", "source") == "Parameter 03-09"


@pytest.fixture
def copy_bus(app, monkeypatch, tmp_path):
    """connect(nodes, firmware) -> the mock drives by node. Backups go under tmp_path; every confirm of the
    copy window lands in `asked` and gets `answer[0]`; every other box lands in `boxes`."""
    from dexmart import MockDrive
    from dexmart_hmi import app as app_mod
    from dexmart_hmi import copy_params

    bus = SimpleNamespace(asked=[], answer=[True], boxes=[], backups=tmp_path / "backups")
    monkeypatch.setattr(copy_params, "backup_dir", lambda: bus.backups)
    monkeypatch.setattr(
        "tkinter.messagebox.askyesno", lambda _t, text, **_k: bus.asked.append(text) or bus.answer[0]
    )
    for kind in ("showwarning", "showinfo", "showerror"):
        monkeypatch.setattr(f"tkinter.messagebox.{kind}", lambda _t, text, **_k: bus.boxes.append(text))

    def connect(nodes="6-8", firmware=None):
        versions = firmware or {}
        monkeypatch.setattr(
            app_mod,
            "_mock_drives",
            lambda wanted: [
                MockDrive(n, firmware_version=versions[n]) if n in versions else MockDrive(n) for n in wanted
            ],
        )
        app.settings["nodes"] = nodes
        _connect(app)
        _until(app, lambda: app.online == set(app.controller.motors))
        return app.controller.transport.drives

    bus.connect = connect
    return bus


def _copy_dialog(app):
    from dexmart_hmi.copy_params import CopyDialog

    dialog = CopyDialog(app)
    app.update()
    return dialog


def _press(tree, iid, key="<space>"):
    """A key on a row the user reached with the arrow keys."""
    tree.focus_force()
    tree.selection_set(iid)
    tree.focus(iid)
    tree.update()
    tree.event_generate(key)
    tree.update()


def _click(tree, iid, column="#1"):
    tree.see(iid)
    tree.update()
    x, y, w, h = tree.bbox(iid, column)
    tree.event_generate("<Button-1>", x=x + w // 2, y=y + h // 2)
    tree.event_generate("<ButtonRelease-1>", x=x + w // 2, y=y + h // 2)
    tree.update()


def _click_heading(tree, x=10):
    tree.update()
    tree.event_generate("<Button-1>", x=x, y=8)
    tree.event_generate("<ButtonRelease-1>", x=x, y=8)
    tree.update()


def _compare(app, dialog):
    dialog.compare_btn.invoke()
    _until(app, lambda: not dialog.busy, 60.0)


def _copy(app, dialog):
    dialog.go_btn.invoke()
    _until(app, lambda: not dialog.busy, 60.0)


def _cells(tree, iid):
    return [str(v) for v in tree.item(iid, "values")]


def _labelled(root, text):
    """The one button under root with this text."""
    found = [w for w in _descendants(root) if w.winfo_class() == "TButton" and w.cget("text") == text]
    assert len(found) == 1, (text, found)
    return found[0]


def _descendants(widget):
    for child in widget.winfo_children():
        yield child
        yield from _descendants(child)


def test_copy_compares_first_and_writes_only_the_ticked_differences(app, copy_bus):
    import json

    drives = copy_bus.connect("6-8")
    src = drives[6]
    src.eep[(1, 4)], src.eep[(2, 1)], src.eep[(3, 5)], src.eep[(9, 1)] = 3500, 800, 200, 5
    drives[8].eep[(1, 4)] = 3500  # node 8 already holds it
    dialog = _copy_dialog(app)
    assert dialog.targets.get_children() == ("7", "8") and dialog.go_btn.instate(["disabled"])
    _click(dialog.targets, "7", "#3")  # anywhere on the row
    _press(dialog.targets, "8")
    assert dialog.chosen == {7, 8} and _cells(dialog.targets, "7")[0] == "☑"
    _compare(app, dialog)
    table = dialog.table
    assert table.rows() == ("01-04", "02-01", "03-05")  # 09-01 differs too: group 09 is left out
    assert _cells(table.left, "01-04") == ["☑", "01-04", "M1: 無載全轉速", "3500"]
    assert _cells(table.right, "01-04") == ["0 → 3500", "="]
    assert _cells(table.right, "02-01") == ["0 → 800", "0 → 800"]
    status = dialog.status.cget("text")
    assert "將寫入 3 列" in status and "不複製但不同 1 列" in status
    assert not drives[7].eep[(1, 4)] and not copy_bus.asked  # comparing wrote nothing and asked nothing
    _click(table.left, "03-05")  # the tick cell: leave this row out
    assert _cells(table.right, "03-05") == ["100", "100"] and "已取消 1 列" in dialog.status.cget("text")
    _copy(app, dialog)
    assert "Node 7：2" in copy_bus.asked[0] and "Node 8：1" in copy_bus.asked[0]
    assert (drives[7].eep[(1, 4)], drives[7].eep[(2, 1)], drives[8].eep[(2, 1)]) == (3500, 800, 800)
    assert drives[7].eep[(3, 5)] == drives[8].eep[(3, 5)] == 100  # unticked
    assert drives[7].eep[(9, 1)] == drives[8].eep[(9, 1)] == 0  # excluded
    for node in (7, 8):
        (backup,) = copy_bus.backups.glob(f"eep-node{node}-*.json")
        assert json.loads(backup.read_text(encoding="utf-8"))["values"]["02-01"] == 0
        row = _cells(dialog.result, str(node))
        assert row[:3] == [f"Node {node}", "2" if node == 7 else "1", "讀回與來源相同"] and row[3] == str(
            backup
        )
    assert str(backup) not in dialog.detail.get("1.0", "end")  # the first row is selected: node 7
    dialog.result.selection_set("8")
    app.update()
    assert str(backup) in dialog.detail.get("1.0", "end") and "Node 8" in dialog.detail.get("1.0", "end")
    assert "2／2" in dialog.status.cget("text") and dialog.go_btn.instate(["disabled"])
    assert not copy_bus.boxes
    dialog.destroy()


def test_copy_a_click_on_a_target_value_selects_the_row_and_keeps_its_tick(app, copy_bus):
    drives = copy_bus.connect("6-8")
    drives[6].eep[(1, 4)], drives[6].eep[(2, 1)] = 3500, 800
    dialog = _copy_dialog(app)
    _click_heading(dialog.targets)
    _compare(app, dialog)
    table = dialog.table
    _click(table.right, "02-01", "#1")  # node 7's value: the first column there is not a tick
    assert dialog.unticked == set() and _cells(table.left, "02-01")[0] == "☑"
    assert table.left.selection() == ("02-01",)
    _click(table.left, "02-01")
    assert dialog.unticked == {"02-01"}
    _click(table.right, "02-01", "#1")
    _click(table.right, "02-01", "#2")
    assert dialog.unticked == {"02-01"}  # a look at the values does not bring the row back
    _press(table.right, "02-01")  # Space works on either half
    assert dialog.unticked == set()
    dialog.destroy()


def test_copy_writes_nothing_when_the_source_changed_after_the_comparison(app, copy_bus):
    drives = copy_bus.connect("6-7")
    drives[6].eep[(1, 4)] = 3500
    dialog = _copy_dialog(app)
    _press(dialog.targets, "7")
    _compare(app, dialog)
    assert _cells(dialog.table.right, "01-04") == ["0 → 3500"]
    drives[6].eep[(1, 4)] = 3000  # edited on the parameter page while this window stayed open
    _copy(app, dialog)
    assert drives[7].eep[(1, 4)] == 0 and not list(copy_bus.backups.glob("*.json"))
    assert "重新比較" in dialog.status.cget("text")
    assert dialog.table.rows() == () and dialog.go_btn.instate(["disabled"])
    _compare(app, dialog)
    assert _cells(dialog.table.right, "01-04") == ["0 → 3000"]
    assert not copy_bus.boxes
    dialog.destroy()


@pytest.mark.parametrize("moment", ["while comparing", "after the comparison", "during the confirm"])
def test_copy_writes_no_engineer_row_once_the_access_level_dropped(app, copy_bus, monkeypatch, moment):
    from dexmart_hmi import copy_params

    drives = copy_bus.connect("6-7")
    app.access_level = 3
    catalog = app.motor.catalog
    kept_back = set(copy_params.motor_offset_ids(app.motor))
    pid = next(
        p
        for p, e in sorted(catalog.items())
        if e.lv == "1" and e.raw_max > 0 and not e.check_drive_range and p not in kept_back and p[:2] != "09"
    )
    row = (int(pid[:2]), int(pid[3:]))
    drives[6].eep[row] = catalog[pid].raw_max
    assert drives[7].eep[row] != drives[6].eep[row]
    dialog = _copy_dialog(app)
    _press(dialog.targets, "7")
    if moment == "while comparing":
        dialog.compare_btn.invoke()
        app.set_access_level(0)  # before the read comes back: the table would name the row
        _until(app, lambda: not dialog.busy, 60.0)
    else:
        _compare(app, dialog)
        assert pid in dialog.table.rows() and dialog.go_btn.instate(["!disabled"])
        if moment == "after the comparison":
            app.set_access_level(0)
        else:
            monkeypatch.setattr(
                "tkinter.messagebox.askyesno", lambda *a, **k: app.set_access_level(0) or True
            )
        _copy(app, dialog)
        assert not copy_bus.asked
    assert drives[7].eep[row] != drives[6].eep[row] and not list(copy_bus.backups.glob("*.json"))
    assert dialog.table.rows() == () and pid in dialog.excluded and dialog.go_btn.instate(["disabled"])
    assert dialog.status.cget("text") == "存取等級已變更，請重新比較。"  # why the table is empty
    dialog.destroy()


@pytest.mark.parametrize("level", [0, 3])
def test_copy_refuses_a_row_the_targets_own_file_keeps_back(app, copy_bus, level):
    """06-27 is named (Lv 0) in OMS2MD1 V0101 (the source and node 7) and reserved in V0100 (node 8). Motor
    refuses it at level 0; at level 3 a row reserved in the target is never chosen by default either."""
    drives = copy_bus.connect("6-8", firmware={6: V101, 7: V101})
    drives[6].eep[(6, 27)] = 50
    app.set_access_level(level)
    sent = app.controller.transport.sent

    def writes_to_8(since):
        return [f for f in sent[since:] if f.can_id == 0x608 and f.data[0] & 0xE0 == 0x20]

    dialog = _copy_dialog(app)
    _click_heading(dialog.targets)
    _compare(app, dialog)
    assert _cells(dialog.table.right, "06-27") == ["0 → 50", "✕ 0"]
    assert "目標拒絕 1 格" in dialog.status.cget("text")
    dialog.table.select("06-27")
    app.update()
    assert "Node 8：目前 0，目標拒絕，不寫入" in dialog.detail.get("1.0", "end")
    assert "reserved" in dialog.detail.get("1.0", "end")
    mark = len(sent)
    _copy(app, dialog)
    assert (drives[7].eep[(6, 27)], drives[8].eep[(6, 27)]) == (50, 0) and not writes_to_8(mark)
    report = dialog.reports[1]
    assert (report.node, report.written, report.refused, report.idle) == (8, 0, 1, True)
    _compare(app, dialog)
    assert _cells(dialog.table.right, "06-27") == ["=", "✕ 0"]
    assert not copy_bus.boxes
    dialog.destroy()


@pytest.mark.parametrize("level", [0, 3])
@pytest.mark.parametrize("moment", ["after the comparison", "during the confirm"])
def test_copy_writes_no_row_the_targets_new_parameter_file_locks(app, copy_bus, monkeypatch, moment, level):
    """06-27 is named in OMS2MD1 V0101 and reserved in V0100."""
    drives = copy_bus.connect("6-7", firmware={6: V101, 7: V101})
    drives[6].eep[(6, 27)] = 50
    app.set_access_level(level)
    dialog = _copy_dialog(app)
    _press(dialog.targets, "7")
    _compare(app, dialog)
    assert _cells(dialog.table.right, "06-27") == ["0 → 50"]
    target = app.controller.motors[7]
    if moment == "after the comparison":
        target.use_driver_file(("OMS2", "MD1", 100))
    else:
        monkeypatch.setattr(
            "tkinter.messagebox.askyesno",
            lambda *a, **k: target.use_driver_file(("OMS2", "MD1", 100)) or True,
        )
    mark = len(app.controller.transport.sent)
    _copy(app, dialog)
    assert not _downloads(app, 7, mark) and drives[7].eep[(6, 27)] == 0
    assert not list(copy_bus.backups.glob("*.json")) and not dialog.reports
    assert dialog.table.rows() == () and dialog.go_btn.instate(["disabled"])
    assert dialog.status.cget("text") == "目標的驅動器型號在比較之後改變了，未寫入，請重新比較。"
    _compare(app, dialog)
    assert _cells(dialog.table.right, "06-27") == ["✕ 0"]
    assert not copy_bus.boxes
    dialog.destroy()


def _downloads(app, node, since):
    """The SDO downloads sent to a node after frame number `since`."""
    sent = app.controller.transport.sent
    return [f for f in sent[since:] if f.can_id == 0x600 + node and f.data[0] & 0xE0 == 0x20]


@pytest.mark.parametrize("level", [0, 3])
def test_copy_writes_no_row_locked_by_a_file_change_still_waiting_in_the_worker(app, copy_bus, level):
    """06-27 is named in OMS2MD1 V0101, reserved in V0100."""
    import threading

    from dexmart_hmi.app import AdvancedDialog

    drives = copy_bus.connect("6-7", firmware={6: V101, 7: V101})
    drives[6].eep[(1, 4)], drives[6].eep[(6, 27)] = 3500, 50
    app.set_access_level(level)
    dialog = _copy_dialog(app)
    _press(dialog.targets, "7")
    _compare(app, dialog)
    assert _cells(dialog.table.right, "06-27") == ["0 → 50"]
    app.select_axis(7)  # 驅動器型號 goes to the current axis
    target = app.motor
    release = threading.Event()
    try:
        app.worker.submit(release.wait)
        advanced = AdvancedDialog(app, app)
        advanced._use(("OMS2", "MD1", 100))
        advanced.destroy()
        app.update()
        assert target.forced_file is None
        mark = len(app.controller.transport.sent)
        dialog.go_btn.invoke()
        assert len(copy_bus.asked) == 1 and dialog.busy and target.forced_file is None
    finally:
        release.set()
    _until(app, lambda: not dialog.busy, 60.0)
    assert target.forced_file == ("OMS2", "MD1", 100)
    assert not _downloads(app, 7, mark) and (drives[7].eep[(1, 4)], drives[7].eep[(6, 27)]) == (0, 0)
    assert not list(copy_bus.backups.glob("*.json")) and not dialog.reports
    assert dialog.table.rows() == () and dialog.go_btn.instate(["disabled"])
    assert dialog.status.cget("text") == "目標的驅動器型號在比較之後改變了，未寫入，請重新比較。"
    _compare(app, dialog)
    assert _cells(dialog.table.right, "06-27") == ["✕ 0"]
    assert _cells(dialog.table.right, "01-04") == ["0 → 3500"]
    dialog.destroy()


def _engineer_row(app):
    """An engineer-level row of the current axis's file that the copy takes by default, set to its maximum
    on the source drive: a copy at level 3 writes it."""
    from dexmart_hmi import copy_params

    catalog = app.motor.catalog
    kept_back = set(copy_params.motor_offset_ids(app.motor))
    pid = next(
        p
        for p, e in sorted(catalog.items())
        if e.lv == "1" and e.raw_max > 0 and not e.check_drive_range and p not in kept_back and p[:2] != "09"
    )
    return pid, (int(pid[:2]), int(pid[3:]))


def _held_read(app, node, pid, armed):
    """Wrap a mock drive so that, once armed() is true, the next SDO read of pid's EEP address waits for
    `go` (set `reached` first). `levels` gets the access level at every download of that address."""
    from dexmart.params import ParamId

    drive = app.controller.transport.drives[node]
    index, sub = ParamId.parse(pid).address("eep")
    held = SimpleNamespace(reached=threading.Event(), go=threading.Event(), levels=[])
    handle = drive.handle

    def hooked(frame, now=None):
        ours = frame.can_id == 0x600 + node and frame.data[1] | frame.data[2] << 8 == index
        if ours and frame.data[3] == sub:
            if frame.data[0] & 0xE0 == 0x20:
                held.levels.append(app.access_level)
            elif frame.data[0] == 0x40 and armed() and not held.reached.is_set():
                held.reached.set()
                held.go.wait(30.0)
        return handle(frame, now)

    drive.handle = hooked
    return held


REFUSED_LEVEL = "參數寫入進行中，存取等級維持 3，寫入結束後再變更。"


def test_copy_keeps_the_access_level_while_a_target_answers_a_row_late(app, copy_bus):
    """write_many reads a row before it writes it: a level drop while that read waits would send a row the
    new level locks. 進階設定 refuses the change until the copy has ended."""
    from dexmart_hmi.app import AdvancedDialog

    drives = copy_bus.connect("6-7")
    app.access_level = 3
    pid, row = _engineer_row(app)
    drives[6].eep[row] = app.motor.catalog[pid].raw_max
    dialog = _copy_dialog(app)
    _press(dialog.targets, "7")
    _compare(app, dialog)
    assert pid in dialog.table.rows()
    held = _held_read(app, 7, pid, lambda: any(copy_bus.backups.glob("*.json")))
    try:
        dialog.go_btn.invoke()
        _until(app, held.reached.is_set, 60.0)
        advanced = AdvancedDialog(app, app)
        advanced._unlock()  # an empty password asks for level 0
        assert app.access_level == 3 and advanced.level_text.cget("text") == "3"
        assert app.status_label.cget("text") == REFUSED_LEVEL
        assert len(copy_bus.asked) == 1  # the copy's confirm only: no 存取等級已設為 box
    finally:
        held.go.set()
    _until(app, lambda: not dialog.busy, 60.0)
    assert held.levels == [3] and drives[7].eep[row] == drives[6].eep[row]
    assert dialog.reports[0].error == "" and not copy_bus.boxes
    copy_bus.answer[0] = False
    advanced._unlock()  # the copy has ended: the change goes through
    assert app.access_level == 0 and advanced.level_text.cget("text") == "0"
    advanced.destroy()
    dialog.destroy()


def test_copy_keeps_the_access_level_after_its_window_closed_until_the_write_ends(app, copy_bus):
    """The job outlives the window: closing it mid-copy does not let the level drop under the write."""
    drives = copy_bus.connect("6-7")
    app.access_level = 3
    pid, row = _engineer_row(app)
    drives[6].eep[row] = app.motor.catalog[pid].raw_max
    dialog = _copy_dialog(app)
    _press(dialog.targets, "7")
    _compare(app, dialog)
    release = threading.Event()
    try:
        app.worker.submit(release.wait)
        dialog.go_btn.invoke()
        assert len(copy_bus.asked) == 1 and dialog.busy
        dialog.destroy()
        assert not app.set_access_level(0) and app.access_level == 3
        assert app.status_label.cget("text") == REFUSED_LEVEL
    finally:
        release.set()
    _until(app, lambda: drives[7].eep[row] == drives[6].eep[row], 60.0)
    _until(app, lambda: app.set_access_level(0), 60.0)
    assert app.access_level == 0


def test_copy_keeps_the_access_level_while_a_stop_drops_the_waiting_copy(app, copy_bus):
    drives = copy_bus.connect("6-7")
    app.access_level = 3
    pid, row = _engineer_row(app)
    drives[6].eep[row] = app.motor.catalog[pid].raw_max
    dialog = _copy_dialog(app)
    _press(dialog.targets, "7")
    _compare(app, dialog)
    release = threading.Event()
    try:
        app.worker.submit(release.wait)
        dialog.go_btn.invoke()
        assert not app.set_access_level(0)
        app.worker.clear()  # what the emergency stop does to queued jobs
    finally:
        release.set()
    _until(app, lambda: not dialog.busy, 60.0)
    assert app.set_access_level(0) and drives[7].eep[row] != drives[6].eep[row]
    dialog.destroy()


def test_file_write_keeps_the_access_level_while_the_drive_answers_a_row_late(multi, monkeypatch):
    from dexmart.snapshot import Snapshot
    from dexmart_hmi.pages import FileWindow

    asked, boxes = [], []
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda title, text, **k: asked.append(text) or True)
    for kind in ("showwarning", "showinfo", "showerror"):
        monkeypatch.setattr(f"tkinter.messagebox.{kind}", lambda title, text, **k: boxes.append(text))
    drive = multi.controller.transport.drives[6]
    new = drive.eep[(1, 23)] + 5
    multi.access_level = 3  # 01-23 is engineer-level
    window = FileWindow(multi, "other.json", {"eep": Snapshot("eep", {"01-23": new})})
    held = _held_read(multi, 6, "01-23", lambda: bool(asked))
    try:
        window.write_all()
        _until(multi, held.reached.is_set, 30.0)
        assert not multi.set_access_level(0) and multi.access_level == 3
        assert multi.status_label.cget("text") == REFUSED_LEVEL
    finally:
        held.go.set()
    _until(multi, lambda: boxes, 30.0)
    assert boxes == ["完成!\n驅動器需要重新上電才會生效"] and drive.eep[(1, 23)] == new
    assert held.levels == [3] and multi.set_access_level(0)
    window.destroy()


def test_file_write_sends_no_row_a_driver_file_change_queued_ahead_of_it_locks(multi, monkeypatch):
    """進階設定 hands the file change to the worker: behind a long job it runs after the confirm and before
    the write. 06-27 is named in OMS2MD1 V0101 and reserved in V0100."""
    from dexmart.snapshot import Snapshot
    from dexmart_hmi.app import AdvancedDialog
    from dexmart_hmi.pages import FileWindow

    asked, boxes = [], []
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda title, text, **k: asked.append(text) or True)
    for kind in ("showwarning", "showinfo", "showerror"):
        monkeypatch.setattr(f"tkinter.messagebox.{kind}", lambda title, text, **k: boxes.append(text))
    m = multi.motor
    m.use_driver_file(("OMS2", "MD1", 101))
    drive = multi.controller.transport.drives[6]
    old = drive.eep[(6, 27)]
    window = FileWindow(multi, "other.json", {"eep": Snapshot("eep", {"06-27": old + 5})})
    release = threading.Event()
    try:
        window.write_all()
        multi.worker.submit(release.wait)
        advanced = AdvancedDialog(multi, multi)
        advanced._use(("OMS2", "MD1", 100))
        advanced.destroy()
        _until(multi, lambda: asked, 30.0)
        assert m.forced_file == ("OMS2", "MD1", 101)
    finally:
        release.set()
    _until(multi, lambda: boxes, 30.0)
    assert m.forced_file == ("OMS2", "MD1", 100) and drive.eep[(6, 27)] == old
    assert "驅動器型號已變更，未寫入。" in boxes[0] and window.status.cget("text") == "未寫入"
    window.destroy()


def test_file_row_write_sends_nothing_after_a_driver_file_change_queued_ahead_of_it(multi, monkeypatch):
    """Double-click on 06-27 under OMS2MD1 V0101, where it is named; 進階設定 queues V0100, where it is
    reserved, ahead of the write. At access level 3 Motor writes reserved rows, so the row the operator
    confirmed under the old file is not written."""
    from dexmart.snapshot import Snapshot
    from dexmart_hmi.app import AdvancedDialog
    from dexmart_hmi.pages import FileWindow

    boxes = []
    for kind in ("showwarning", "showinfo", "showerror"):
        monkeypatch.setattr(f"tkinter.messagebox.{kind}", lambda title, text, **k: boxes.append(text))
    m = multi.motor
    m.use_driver_file(("OMS2", "MD1", 101))
    multi.set_access_level(3)
    drive = multi.controller.transport.drives[6]
    drive.max[(6, 27)], drive.eep[(6, 27)], drive.ram[(6, 27)] = 99, 0, 0
    window = FileWindow(multi, "other.json", {"eep": Snapshot("eep", {"06-27": 5})})
    release = threading.Event()

    def confirm_then_change_the_file(*_a, **_k):
        multi.worker.submit(release.wait)
        advanced = AdvancedDialog(multi, multi)
        advanced._use(("OMS2", "MD1", 100))
        advanced.destroy()
        return True

    monkeypatch.setattr("tkinter.messagebox.askyesno", confirm_then_change_the_file)
    try:
        window.tree.selection_set("06-27")
        window._write_one(None)
    finally:
        release.set()
    _until(multi, lambda: boxes or drive.eep[(6, 27)] == 5, 30.0)
    assert m.forced_file == ("OMS2", "MD1", 100) and drive.eep[(6, 27)] == 0
    assert "driver file changed" in boxes[0]
    window.destroy()


def test_file_window_write_while_mit_streams_on_another_axis_opens_no_box(multi, monkeypatch):
    """The window is bound to node 6, node 7 is selected and MIT streams: a box would hide the stop button."""
    from dexmart.snapshot import Snapshot
    from dexmart_hmi.pages import FileWindow

    boxes = []
    for kind in ("showwarning", "showinfo", "showerror", "askyesno"):
        monkeypatch.setattr(f"tkinter.messagebox.{kind}", lambda *a, kind=kind, **k: boxes.append(kind))
    window = FileWindow(multi, "other.json", {"eep": Snapshot("eep", {"01-04": 4000})})
    assert "Node 6" in window.title()
    multi.select_axis(7)
    monkeypatch.setattr(multi, "mit_active", lambda: True)
    notes = []
    monkeypatch.setattr(multi, "note", lambda text, *a: notes.append(text))
    window.write_all()
    window.tree.selection_set("01-04")
    window._write_one(None)
    window.compare()
    _pump(multi, 0.5)
    assert not boxes and len(notes) == 3
    window.destroy()


def test_file_window_on_its_own_axis_opens_no_box_while_mit_streams_on_another(multi, monkeypatch):
    """MIT streams on node 7 while the window's node 6 is selected: the row confirm and the compare result
    are boxes that would hide the stop button."""
    from dexmart.snapshot import Snapshot
    from dexmart_hmi.pages import FileWindow

    boxes = []
    for kind in ("showwarning", "showinfo", "showerror", "askyesno"):
        monkeypatch.setattr(
            f"tkinter.messagebox.{kind}", lambda *a, kind=kind, **k: boxes.append(kind) or True
        )
    drive = multi.controller.transport.drives[6]
    old = drive.eep[(1, 4)]
    window = FileWindow(multi, "other.json", {"eep": Snapshot("eep", {"01-04": old + 1})})
    assert "Node 6" in window.title() and multi.motor.node == 6
    monkeypatch.setattr(multi, "mit_active", lambda: True)
    notes = []
    monkeypatch.setattr(multi, "note", lambda text, *a: notes.append(text))
    window.tree.selection_set("01-04")
    window._write_one(None)
    window.compare()
    _pump(multi, 1.0)
    assert not boxes and len(notes) == 2 and drive.eep[(1, 4)] == old
    window.destroy()


def test_file_write_sends_nothing_when_the_level_dropped_while_it_read_the_drive(multi, monkeypatch):
    """The rows are chosen when 寫入驅動器 is pressed; the backup read takes seconds before the confirm."""
    from dexmart.snapshot import Snapshot
    from dexmart_hmi.pages import FileWindow

    asked = []
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda title, text, **k: asked.append(text) or True)
    drive = multi.controller.transport.drives[6]
    old = drive.eep[(1, 23)]
    multi.access_level = 3
    window = FileWindow(multi, "other.json", {"eep": Snapshot("eep", {"01-23": old + 5})})
    release = threading.Event()
    try:
        multi.worker.submit(release.wait)
        window.write_all()
        assert multi.set_access_level(0)  # nothing is written yet: the change goes through
    finally:
        release.set()
    _until(multi, lambda: window.status.cget("text") == "存取等級已變更，未寫入。", 30.0)
    _pump(multi, 0.3)
    assert not asked and drive.eep[(1, 23)] == old
    window.destroy()


def test_copy_to_sends_no_row_the_level_keeps_back(multi, monkeypatch, tmp_path):
    """Motor asks the rule when each row goes out: 01-23 is engineer-level in OMS2MD1 V0100."""
    from dexmart_hmi import copy_params, copy_plan

    monkeypatch.setattr(copy_params, "backup_dir", lambda: tmp_path)
    target, drive = multi.controller.motors[7], _drive_of(multi, 7)
    old = drive.eep[(1, 23)]
    rep = copy_params.copy_to({"01-04": 3500, "01-23": old + 5}, target, "t")
    assert (rep.written, rep.not_run) == (0, 2) and "access level 3" in rep.error
    assert drive.eep[(1, 4)] != 3500 and drive.eep[(1, 23)] == old
    multi.controller.access_level = 3

    def drop():
        if drive.eep[(1, 4)] == 3500:
            multi.controller.access_level = 0
        return False

    during = copy_params.copy_to({"01-04": 3500, "01-23": old + 5}, target, "t", stop=drop)
    assert (during.written, during.failed_at) == (1, "01-23") and drive.eep[(1, 23)] == old
    assert "access level 3" in during.error and not copy_plan.succeeded(during)


def test_copy_to_reads_nothing_back_when_the_target_refuses_the_whole_write(multi, monkeypatch, tmp_path):
    from dexmart_hmi import copy_params, copy_plan

    monkeypatch.setattr(copy_params, "backup_dir", lambda: tmp_path)
    sent = len(multi.controller.transport.sent)
    rep = copy_params.copy_to({"01-04": 3500, "02-01": 20000}, multi.controller.motors[7], "t")
    assert rep.error.startswith("未寫入") and (rep.written, rep.not_run) == (0, 2)  # 02-01 allows 1..10000
    assert rep.backup and not rep.read_back and copy_plan.outcome(rep) == rep.error
    assert _drive_of(multi, 7).eep[(1, 4)] != 3500
    reads = [f for f in multi.controller.transport.sent[sent:] if f.can_id == 0x607]
    assert len(reads) < 2 * 288  # the backup, and no second read of the whole EEP


def test_copy_write_waits_for_a_comparison_of_the_current_choices(app, copy_bus):
    drives = copy_bus.connect("6-8")
    drives[6].eep[(1, 4)] = 3500
    app.access_level = 3
    dialog = _copy_dialog(app)
    dialog.go_btn.invoke()
    _press(dialog.targets, "7")
    dialog.go_btn.invoke()
    assert not copy_bus.asked and not dialog.busy  # nothing was compared: the button is off
    _compare(app, dialog)
    assert dialog.go_btn.instate(["!disabled"]) and dialog.table.rows() == ("01-04",)
    _press(dialog.targets, "8")  # another target: the table no longer says what a write would do
    assert dialog.go_btn.instate(["disabled"]) and dialog.table.rows() == ()
    assert dialog.status.cget("text") == ""
    dialog.go_btn.invoke()
    assert not copy_bus.asked and drives[7].eep[(1, 4)] == 0
    _compare(app, dialog)
    assert dialog.go_btn.instate(["!disabled"])
    menu = dialog.menus[1]
    menu.button.event_generate("<ButtonPress-1>")
    app.update()
    _press(menu.tree, "01-04")  # an exclusion changed
    assert dialog.go_btn.instate(["disabled"]) and dialog.table.rows() == ()
    _compare(app, dialog)
    assert dialog.table.rows() == () and "將寫入 0 列" in dialog.status.cget("text")
    assert dialog.go_btn.instate(["disabled"])  # nothing to write
    dialog.destroy()


def test_copy_exclusion_menus_stay_open_and_work_from_the_keyboard(app, copy_bus):
    copy_bus.connect("6-7")
    app.access_level = 3
    dialog = _copy_dialog(app)
    catalog = app.motor.catalog
    assert list(dialog.menus) == sorted({int(pid[:2]) for pid in catalog})
    assert dialog.menus[9].button.cget("text") == "09 (32)"  # communication: all left out
    assert {"01-07", "09-19"} <= dialog.excluded and "01-04" not in dialog.excluded
    menu = dialog.menus[3]
    assert menu.button.cget("text") == "03 (17)"  # 03-16..03-32 are reserved: left out until unticked
    menu.button.focus_force()
    app.update()
    menu.button.event_generate("<space>")
    app.update()
    assert menu.popup is not None and app.focus_get() is menu.tree
    assert "03 Speed" in [w.cget("text") for w in _descendants(menu.popup) if w.winfo_class() == "TLabel"]
    assert _cells(menu.tree, "03-02")[1:] == ["03-02", catalog["03-02"].name]
    menu.tree.event_generate("<space>")
    menu.tree.event_generate("<Down>")
    menu.tree.event_generate("<space>")
    app.update()
    assert {"03-01", "03-02"} <= dialog.excluded and menu.popup is not None  # still open after two ticks
    assert menu.button.cget("text") == "03 (19)" and _cells(menu.tree, "03-02")[0] == "☑"
    menu.tree.event_generate("<Return>")
    app.update()
    assert menu.popup is None and app.focus_get() is menu.button
    comm = dialog.menus[9]
    comm.button.event_generate("<ButtonPress-1>")
    app.update()
    _press(comm.tree, "09-19")
    assert "09-19" in dialog.excluded  # the node id is never copied
    _labelled(comm.popup, "清除").invoke()
    assert {pid for pid in dialog.excluded if pid.startswith("09-")} == {"09-19", "09-23", "09-24", "09-25"}
    assert comm.button.cget("text") == "09 (4)" and comm.popup is not None
    _labelled(comm.popup, "全選").invoke()
    assert comm.button.cget("text") == "09 (32)"
    dialog.event_generate("<ButtonPress-1>", x=5, y=5)  # a click elsewhere in the window closes the list
    app.update()
    assert comm.popup is None
    reserved = next(pid for pid, e in catalog.items() if e.unnamed and pid.startswith("06-"))
    io = dialog.menus[6]
    io.button.event_generate("<ButtonPress-1>")
    app.update()
    _labelled(io.popup, "清除").invoke()
    assert reserved in dialog.excluded
    _press(io.tree, reserved)
    assert reserved not in dialog.excluded
    _labelled(io.popup, "全選").invoke()
    assert reserved in dialog.excluded
    dialog.destroy()


def test_copy_exclusion_menus_lock_reserved_rows_at_access_level_0(app, copy_bus):
    copy_bus.connect("6-7")
    dialog = _copy_dialog(app)
    reserved = next(pid for pid, e in app.motor.catalog.items() if e.unnamed and pid.startswith("06-"))
    assert [dialog.menus[g].button.cget("text") for g in (3, 9)] == ["03 (17)", "09 (32)"]
    io = dialog.menus[6]
    io.button.event_generate("<ButtonPress-1>")
    app.update()
    _press(io.tree, reserved)
    assert reserved in dialog.excluded
    _labelled(io.popup, "清除").invoke()
    assert reserved in dialog.excluded
    comm = dialog.menus[9]
    comm.button.event_generate("<ButtonPress-1>")
    app.update()
    _labelled(comm.popup, "清除").invoke()
    assert {pid for pid in dialog.excluded if pid.startswith("09-")} == {"09-19"} | {
        f"09-{n}" for n in range(23, 32)
    }
    dialog.destroy()


def test_copy_shows_a_row_the_target_would_refuse_and_never_sends_it(app, copy_bus):
    drives = copy_bus.connect("6-7")
    drives[6].eep[(1, 4)], drives[6].eep[(2, 1)] = 3500, 20000  # 02-01: the file allows 1..10000
    dialog = _copy_dialog(app)
    _press(dialog.targets, "7")
    _compare(app, dialog)
    assert dialog.table.rows() == ("01-04", "02-01")
    assert _cells(dialog.table.right, "02-01") == ["✕ 0"] and "目標拒絕 1 格" in dialog.status.cget("text")
    dialog.table.select("02-01")
    app.update()
    assert "1..10000" in dialog.detail.get("1.0", "end")
    _copy(app, dialog)
    assert (drives[7].eep[(1, 4)], drives[7].eep[(2, 1)]) == (3500, 0)
    (report,) = dialog.reports
    assert (report.written, report.refused, report.diff) == (1, 1, [])
    dialog.destroy()


V101 = "OMS2MD1V101b 2026070210T11"


def test_copy_to_two_targets_marks_the_other_firmware_and_asks_again(app, copy_bus):
    drives = copy_bus.connect("6-8", firmware={8: V101})
    drives[6].eep[(1, 4)] = 3500
    dialog = _copy_dialog(app)
    assert dialog.mismatch == {7: "", 8: "韌體不同"}
    assert "韌體不同" in _cells(dialog.targets, "8")[-1] and "mismatch" in dialog.targets.item("8", "tags")
    assert not dialog.targets.item("7", "tags")
    _click_heading(dialog.targets)  # the tick heading: every target
    assert dialog.chosen == {7, 8}
    _compare(app, dialog)
    assert _cells(dialog.table.right, "01-04") == ["0 → 3500", "0 → 3500"]
    copy_bus.answer[0] = False
    _copy(app, dialog)
    assert "Node 8：韌體不同" in copy_bus.asked[0] and "Node 7：韌體" not in copy_bus.asked[0]
    assert drives[7].eep[(1, 4)] == drives[8].eep[(1, 4)] == 0  # No: nothing was written
    assert not list(copy_bus.backups.glob("*.json")) and dialog.go_btn.instate(["!disabled"])
    copy_bus.answer[0] = True
    _copy(app, dialog)
    assert drives[7].eep[(1, 4)] == drives[8].eep[(1, 4)] == 3500
    assert [_cells(dialog.result, n)[2] for n in ("7", "8")] == ["讀回與來源相同"] * 2
    dialog.destroy()


def test_copy_marks_another_device_name(multi):
    from dataclasses import replace

    m7 = multi.controller.motors[7]
    m7._identity = replace(m7.identity, device_name="01-OMS1C-N010RE")
    dialog = _copy_dialog(multi)
    assert dialog.mismatch == {7: "裝置名稱不同"}
    dialog.destroy()


def test_copy_failure_on_one_target_leaves_the_others_processed(app, copy_bus):
    drives = copy_bus.connect("6-8")
    src = drives[6]
    src.eep[(1, 4)], src.eep[(2, 1)], src.eep[(3, 5)] = 3500, 800, 200
    drives[7].max[(2, 1)] = 100  # this drive's own range aborts 02-01 = 800; the file allows it
    dialog = _copy_dialog(app)
    _press(dialog.targets, "7")
    _press(dialog.targets, "8")
    _compare(app, dialog)
    _copy(app, dialog)
    first, second = dialog.reports
    assert (first.node, first.failed_at, first.written, first.not_run) == (7, "02-01", 1, 1)
    assert [row[0] for row in first.diff] == ["02-01", "03-05"] and first.backup
    assert (drives[7].eep[(1, 4)], drives[7].eep[(2, 1)], drives[7].eep[(3, 5)]) == (3500, 0, 100)
    assert (second.node, second.written, second.diff, second.error) == (8, 3, [], "")
    assert (drives[8].eep[(1, 4)], drives[8].eep[(2, 1)], drives[8].eep[(3, 5)]) == (3500, 800, 200)
    outcome = _cells(dialog.result, "7")[2]
    assert outcome.startswith("停在 02-01") and "讀回仍有 2 列不同" in outcome
    assert "bad" in dialog.result.item("7", "tags") and not dialog.result.item("8", "tags")
    detail = dialog.detail.get("1.0", "end")  # the failed target is selected
    assert "Node 7" in detail and "02-01 來源 800／目標 0" in detail and first.backup in detail
    assert "1／2" in dialog.status.cget("text")
    dialog.destroy()


@pytest.mark.parametrize("which", ["single", "group"])
def test_copy_opens_no_box_while_mit_streams(app, copy_bus, monkeypatch, which):
    drives = copy_bus.connect("6-8")
    drives[6].eep[(1, 4)] = 3500
    monkeypatch.setattr(app, "confirm", lambda *a, **k: True)
    dialog = _copy_dialog(app)
    if which == "single":  # the source axis streams
        app.run(app.motor.prepare)
        app.mit.page.enable()
        _until(app, lambda: app.mit.page.active())
    else:  # a target streams in the group window
        page = app.mit_group.page
        app.mit_group.show()
        page.rows[7]["on"].set(True)
        page.enable()
        _until(app, lambda: not page._enabling and app.mit_group.active())
    try:
        dialog.compare_btn.invoke()  # no target ticked
        assert "目標" in app.status_label.cget("text") and not copy_bus.boxes
        _press(dialog.targets, "8")
        _compare(app, dialog)  # reading is allowed: node 8 is not under control
        assert dialog.table.rows() == ("01-04",)
        _copy(app, dialog)
        assert "MIT" in app.status_label.cget("text") and drives[8].eep[(1, 4)] == 0
        if which == "group":
            _press(dialog.targets, "7")
            _compare(app, dialog)  # node 7 is held by MIT: not even compared
            assert dialog.comparison is None and "MIT" in app.status_label.cget("text")
        assert not copy_bus.boxes and not copy_bus.asked
    finally:
        app.emergency_stop()
        dialog.destroy()


def test_copy_writes_nothing_after_a_stop_during_the_confirm(app, copy_bus, monkeypatch):
    drives = copy_bus.connect("6-7")
    drives[6].eep[(1, 4)] = 3500
    dialog = _copy_dialog(app)
    _press(dialog.targets, "7")
    _compare(app, dialog)
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda *a, **k: app.emergency_stop() or True)
    _copy(app, dialog)
    _pump(app, 0.3)
    assert drives[7].eep[(1, 4)] == 0 and not list(copy_bus.backups.glob("*.json"))
    assert dialog.status.cget("text") == "未寫入" and not dialog.reports
    dialog.destroy()


def test_copy_table_scrolls_twelve_targets_beside_fixed_id_and_name(app, copy_bus):
    drives = copy_bus.connect("1-13")
    drives[1].eep[(1, 4)] = 3500
    dialog = _copy_dialog(app)
    assert len(dialog.targets.get_children()) == 12
    _click_heading(dialog.targets)
    _compare(app, dialog)
    table = dialog.table
    assert list(table.right["columns"]) == [str(n) for n in range(2, 14)]
    assert _cells(table.right, "01-04") == ["0 → 3500"] * 12
    assert list(table.left["columns"]) == ["tick", "id", "name", "source"]
    app.update()
    assert table.right.winfo_width() >= 3 * dialog.TARGET_WIDTH  # several targets in view beside the names
    first, last = table.right.xview()
    assert (first, last) != (0.0, 1.0)  # the targets scroll sideways
    table.right.xview_moveto(1.0)
    app.update()
    assert table.left.bbox("01-04", "id")  # id and name stay in view
    dialog.destroy()


def test_diagnosis_opens_in_its_own_window_and_never_edits_another_axis(multi, monkeypatch):
    from dexmart_hmi import pages
    from dexmart_hmi.pages import CalcDialog

    multi.select_axis(6)
    multi.open_axis_monitor(7, "diag")
    w = multi.axis_windows[(7, "diag")]
    assert w.page.motor.node == 7 and w.page.shown()
    _until(multi, lambda: any("01-11" in (r.source or "") for r in w.page.rows.values()), 10.0)
    shown = []
    monkeypatch.setattr(pages.messagebox, "showinfo", lambda t, text, **k: shown.append(text))
    key = next(k for k, r in w.page.rows.items() if "01-11" in (r.source or ""))
    w.page.tree.selection_set(key)
    w.page._edit(None)
    _pump(multi, 0.2)
    assert "Node 7" in shown[-1] and not [c for c in multi.winfo_children() if isinstance(c, CalcDialog)]
    multi.mark_offline(7)
    assert "離線" in w.title()
    w.close()
    assert (7, "diag") not in multi.axis_windows


def test_a_driver_file_change_closes_the_windows_of_that_axis(multi):
    multi.select_axis(6)
    multi.open_axis_monitor(6, "diag")
    multi.open_axis_monitor(6)
    multi.open_axis_monitor(7, "diag")
    multi.motor.use_driver_file(("B01", "VDU2", 401))
    multi.driver_file_changed(multi.motor)
    assert list(multi.axis_windows) == [(7, "diag")]


def test_a_driver_file_change_closes_that_axis_windows_after_a_switch_to_another_axis(multi):
    multi.select_axis(6)
    node6 = multi.motor
    multi.open_axis_monitor(6, "diag")
    multi.open_axis_monitor(7, "diag")
    multi.select_axis(7)
    node6.use_driver_file(("B01", "VDU2", 401))
    multi.driver_file_changed(node6)
    assert list(multi.axis_windows) == [(7, "diag")]


_OTHER_FILE = ("B01", "VDU2", 401)  # names 03-03 "No.0 VR調速上限CCW", not "M1: 數位轉速第2段"


def _keypad_behind_a_queued_driver_file_change(app, monkeypatch, key=_OTHER_FILE):
    """Diag10 names 03-03 (Speed mode, digital setting, number 2); a driver-file change waits in the worker
    queue while the diagnosis row opens the keypad. Returns the keypad and the event that lets the queue run."""
    from dexmart_hmi.app import AdvancedDialog
    from dexmart_hmi.pages import CalcDialog

    _connect(app)
    drive = _drive(app)
    drive.ram[(1, 11)], drive.ram[(1, 12)], drive.od[(0x3046, 3)] = 0, 1, 2
    diag = _diag_refresh(app, lambda rows: rows["Diag10"].resolved == "參數 03-03")
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda *a, **k: None)
    gate = threading.Event()
    app.worker.submit(gate.wait)
    dialog = AdvancedDialog(app, app)
    dialog._use(key)
    dialog.destroy()
    diag.tree.selection_set("Diag10")
    diag._edit(None)
    keypad = next(w for w in app.winfo_children() if isinstance(w, CalcDialog))
    assert keypad.title().startswith("03-03") and app.motor.forced_file is None
    return keypad, gate


def test_a_keypad_write_queued_behind_a_driver_file_change_is_refused(app, monkeypatch):
    keypad, gate = _keypad_behind_a_queued_driver_file_change(app, monkeypatch)
    drive = _drive(app)
    before = drive.ram.get((3, 3))
    keypad.target.set("ram")
    keypad.display.set("1234")
    keypad._ok()
    gate.set()
    _until(app, lambda: app.motor.forced_file == _OTHER_FILE and not app.worker.busy())
    _pump(app, 0.3)
    assert drive.ram.get((3, 3)) == before


def test_a_driver_file_change_closes_an_open_keypad(app, monkeypatch):
    keypad, gate = _keypad_behind_a_queued_driver_file_change(app, monkeypatch)
    gate.set()
    _until(app, lambda: app.motor.forced_file == _OTHER_FILE and not app.worker.busy())
    _pump(app, 0.3)
    assert not keypad.winfo_exists()


def test_a_keypad_write_is_refused_when_the_same_named_file_comes_back_changed(app, monkeypatch):
    """An external file can be replaced on disk: model, firmware and version alone do not say it is the same."""
    from dataclasses import replace

    from dexmart import motor as motor_mod

    real = motor_mod.load_driver_file

    def renamed(*key):
        f = real(*key)
        return replace(f, params={**f.params, "03-03": replace(f.params["03-03"], name="renamed")})

    monkeypatch.setattr(motor_mod, "load_driver_file", renamed)
    same = ("OMS2", "MD1", 100)
    keypad, gate = _keypad_behind_a_queued_driver_file_change(app, monkeypatch, same)
    drive = _drive(app)
    before = drive.ram.get((3, 3))
    keypad.target.set("ram")
    keypad.display.set("1234")
    keypad._ok()
    gate.set()
    _until(app, lambda: app.motor.forced_file == same and not app.worker.busy())
    _pump(app, 0.3)
    assert app.motor.catalog["03-03"].name == "renamed"
    assert drive.ram.get((3, 3)) == before


def test_a_keypad_does_not_show_one_file_and_write_under_another(app, monkeypatch):
    """The file change finishes on the worker while the keypad reads the parameter it shows."""
    from dexmart_hmi.pages import CalcDialog

    _connect(app)
    m, drive = app.motor, _drive(app)
    _until(app, lambda: m.catalog is not None)
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda *a, **k: None)
    monkeypatch.setattr("tkinter.messagebox.showwarning", lambda *a, **k: None)
    old = dict(m.catalog)

    class Racing(dict):
        def __getitem__(self, pid):
            entry = old[pid]
            m.use_driver_file(_OTHER_FILE)  # lands between reading the entry and anything after it
            return entry

    monkeypatch.setattr(m, "_catalog", Racing(old))
    keypad = CalcDialog(app, "03-03", {"eep": 0, "ram": 0})
    assert keypad.title() == "03-03: " + old["03-03"].name
    before = drive.ram.get((3, 3))
    keypad.target.set("ram")
    keypad.display.set("1234")
    keypad._ok()
    _until(app, lambda: not app.worker.busy())
    _pump(app, 0.3)
    assert drive.ram.get((3, 3)) == before
    if keypad.winfo_exists():
        keypad.destroy()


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


def _drive_of(app, node):
    return app.controller.transport.drives[node]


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


def _run_list(win, path) -> None:
    win.load_list(path)
    win.start_list()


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


def test_minimaster_level3_writes_go_through_the_sdk_rules_and_esc_stops_them(app, monkeypatch):
    rec = _recorder(app, monkeypatch)
    _connect(app)
    app.access_level = 3
    win, drive, m = app.minimaster, _drive(app), app.motor
    win.send_frame("606#2B3D300B99000000")
    _until(app, lambda: rec.errors)
    assert "01-11" in rec.errors.pop() and drive.ram[(1, 11)] == 6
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
    real = m._download

    seen = []

    def raced(index, sub, value, what, size=2):
        real(index, sub, value, what, size=size)
        if (index, value) == (0x3014, 1):
            app.stop_gen += 1
            seen.append(drive.od[(0x3014, 0)])

    monkeypatch.setattr(m, "_download", raced)
    assert not app._controlled()
    win.send_frame("606#2B14300001000000")
    _until(app, lambda: seen and not m._net_io_written)
    assert seen == [1] and drive.od[(0x3014, 0)] == 0 and not rec.errors


def test_minimaster_stop_landing_while_switch_on_goes_out_ends_with_disable_voltage(app, monkeypatch):
    from dexmart import cia402

    rec = _recorder(app, monkeypatch)
    _connect(app)
    app.access_level = 3
    win, drive, m = app.minimaster, _drive(app), app.motor
    drive.ram[(1, 11)] = 5
    real = m._download
    fired = []

    def download(index, sub, value, what, size=2):
        if index == 0x6040 and value == cia402.SWITCH_ON and not fired:
            fired.append(1)
            app.stop_gen += 1
            app.controller.run_stops([m])
        real(index, sub, value, what, size=size)

    monkeypatch.setattr(m, "_download", download)
    win.send_frame("606#2B40600007000000")
    _until(app, lambda: fired and not m.cia402().enabled)
    _pump(app, 0.2)
    assert drive.controlwords[-1] == 0x00 and not rec.errors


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
    real = m._download

    def download(index, sub, value, what, size=2):
        real(index, sub, value, what, size=size)
        if index == 0x6040 and value == cia402.SWITCH_ON:
            if event == "logout":
                app._access_level = 0
            else:
                app.stop_gen += 1

    monkeypatch.setattr(m, "_download", download)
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


def test_minimaster_motion_is_refused_under_another_holder_and_while_mit_streams(app, monkeypatch):
    rec = _recorder(app, monkeypatch)
    _connect(app)
    app.access_level = 3
    win = app.minimaster
    monkeypatch.setattr(app, "control_holder", lambda m=None, own=True: Holder.MULTI_DRIVE)
    win.send_frame("006#FFFFFFFFFFFFFFFC")
    assert "Multi-Drive" in rec.errors.pop() and not rec.asked
    monkeypatch.setattr(app, "control_holder", lambda m=None, own=True: None)
    monkeypatch.setattr(app, "mit_active", lambda: True)
    notes = []
    monkeypatch.setattr(app, "note", lambda text, *a, **k: notes.append(text))
    win.send_frame("006#FFFFFFFFFFFFFFFC")
    assert notes and "MIT" in notes[-1] and not rec.asked and not rec.errors


def test_minimaster_motion_is_refused_while_the_cia402_window_holds_the_node(app, monkeypatch):
    """A level-3 frame that set no CiA 402 state must not waive the CiA 402 window's hold."""
    rec = _recorder(app, monkeypatch)
    _ready(rec)
    app.access_level = 3
    win = app.minimaster
    win.send_frame("606#2B413017F4010000")  # RAM 05-23 = 500: a parameter write, not CiA 402 state
    _until(app, lambda: "已送出" in win.status.cget("text"))
    assert not win.held
    _enable(rec)
    asked = len(rec.asked)
    win.send_frame("606#23FF600064000000")  # 60FFh = 100
    assert "CiA 402" in rec.errors.pop() and len(rec.asked) == asked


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
    asked = len(rec.asked)
    win.send_frame("606#23FF600064000000")
    assert "CiA 402" in rec.errors.pop() and len(rec.asked) == asked
    app.emergency_stop()


def test_cia402_window_enable_is_refused_while_a_minimaster_cia402_job_is_queued(app, monkeypatch):
    from dexmart import cia402

    rec = _recorder(app, monkeypatch)
    drive = _ready(rec)
    app.access_level = 3
    win, m = app.minimaster, app.motor
    win.send_frame("606#2B40600006000000")
    _until(app, lambda: drive.controlwords and not win.in_flight)
    worker_busy = threading.Event()
    app.worker.submit(lambda: worker_busy.wait(5))
    win.send_frame("606#2B40600007000000")
    _page(app).do_enable()
    assert "Mini-Master" in rec.warnings.pop() and not _page(app)._busy
    worker_busy.set()
    _until(app, lambda: m.cia402().enabled and not win.in_flight)
    _pump(app, 0.2)
    assert cia402.ENABLE_OPERATION not in drive.controlwords
    assert app.control_holder(m) is Holder.MINI_MASTER
    app.emergency_stop()


def test_cia402_window_enable_is_refused_when_a_minimaster_job_is_queued_during_its_confirm(app, monkeypatch):
    from dexmart import cia402

    rec = _recorder(app, monkeypatch)
    drive = _ready(rec)
    app.access_level = 3
    win, m = app.minimaster, app.motor
    win.send_frame("606#2B40600006000000")
    _until(app, lambda: drive.controlwords and not win.in_flight)
    worker_busy = threading.Event()
    app.worker.submit(lambda: worker_busy.wait(5))
    queued = []

    def confirm(title, text, motor=None, **k):
        rec.asked.append(text)
        if not queued:
            queued.append(True)
            win.send_frame("606#2B40600007000000")
        return True

    monkeypatch.setattr(app, "confirm", confirm)
    _page(app).do_enable()
    assert "Mini-Master" in rec.warnings.pop() and not _page(app)._busy
    assert (m.node, RunKind.CIA402) in win.pending
    worker_busy.set()
    _until(app, lambda: m.cia402().enabled and not win.in_flight)
    _pump(app, 0.2)
    assert cia402.ENABLE_OPERATION not in drive.controlwords
    assert app.control_holder(m) is Holder.MINI_MASTER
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


def test_minimaster_ram_09_16_after_its_net_io_x_is_refused_and_esc_clears_x(app, monkeypatch):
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
    _until(app, lambda: rec.errors or "09-16" in win.status.cget("text"))
    assert drive.ram[(9, 16)] == 0 and m.net_io_on
    app.emergency_stop()
    # the mock stores X = 0 before the stop thread gets the SDO reply and clears net_io_on: wait for both
    _until(app, lambda: drive.od[(0x3014, 0)] == 0 and not m.net_io_on)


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
    monkeypatch.setattr(app, "_run_stops", lambda *a: gate.wait(5.0))
    for window in (app.md_window, app.md_lite_window):
        monkeypatch.setattr(window.page, "close_stop", lambda w=window: events.append(w))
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
    assert "FREE" in text and stopping
    assert app.md_window in before and app.md_lite_window in before
    assert connected is (controller if how == "esc" else None)
    if how == "quit":
        assert "close" in before and "destroy" not in before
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


def _multidrive_frame(node: int, name: str, data2: int = 0) -> str:
    body = bytes([multidrive.code(name)]) + (0).to_bytes(2, "little") + data2.to_bytes(2, "little")
    return f"{default_cob_id('rpdo', 1, node):03X}#{body.hex().upper()}"


def _net_io_x_download(node: int, x: int) -> str:
    return f"{0x600 + node:03X}#{sdo.download_u16_request(NET_IO_X, 0, x).hex().upper()}"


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


def test_minimaster_holds_a_node_it_set_running_and_refuses_its_own_mode_change(app, monkeypatch):
    """A Net IO run Mini-Master started on an axis that is not the current one is reported by control_holder
    (parameter copy and Configure refuse it) and blocks Mini-Master's own 01-11 write; X = 0 ends it."""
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
    assert app.control_holder(m7) is Holder.MINI_MASTER and app.refuse_while_controlled("Configure", m7)
    asked = len(rec.asked)
    win.send_frame("607#2B3D300B05000000")  # RAM 01-11 = 5 on the running node
    assert "模式" in rec.errors.pop() and len(rec.asked) == asked and drive7.ram[(1, 11)] == 6
    monkeypatch.setattr(app, "control_holder", lambda m=None, own=True: None)
    win.send_frame("607#2B3D300B05000000")
    _until(app, lambda: rec.errors)
    assert "模式" in rec.errors.pop() and drive7.ram[(1, 11)] == 6
    monkeypatch.undo()
    rec = _recorder(app, monkeypatch)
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
    assert app.control_holder(m) is Holder.MINI_MASTER and app.refuse_while_controlled("Configure", m)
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


def test_minimaster_job_refuses_6060h_on_a_node_its_switch_on_left_enabled(app, monkeypatch):
    from dexmart import cia402

    rec = _recorder(app, monkeypatch)
    _connect(app)
    app.access_level = 3
    win, drive, m = app.minimaster, _drive(app), app.motor
    drive.ram[(1, 11)] = 5
    win.send_frame("606#2B40600006000000")
    _until(app, lambda: drive.controlwords)
    win.send_frame("606#2B40600007000000")
    _until(
        app, lambda: m.cia402().enabled and drive.controlwords[-1] == cia402.SWITCH_ON and not win.in_flight
    )
    monkeypatch.setattr(app, "control_holder", lambda m=None, own=True: None)
    mode = drive.od[(0x6060, 0)]
    win.send_frame("606#2F60600003000000")
    _until(app, lambda: rec.errors)
    assert "模式" in rec.errors.pop() and drive.od[(0x6060, 0)] == mode
    app.emergency_stop()


@pytest.mark.parametrize("case", ["torque mode", "inverted net io x = 0", "inverted net io x != 0"])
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
    elif case == "inverted net io x = 0":
        drive.ram[(9, 16)] = 1
        frame, text = "606#2B14300000000000", inverted
    else:
        drive.ram[(9, 1)] = FWD
        drive.ram[(9, 16)] = 0b11
        frame, text = "606#2B14300001000000", inverted
    words, mode = list(drive.controlwords), drive.od[(0x6060, 0)]
    win.send_frame(frame)
    _until(app, lambda: rec.errors)
    assert f"SafetyError: {text}" in rec.errors.pop()
    assert drive.controlwords == words and drive.od[(0x6060, 0)] == mode and drive.od[(0x3014, 0)] == 0
    assert not win.held


def test_minimaster_refused_write_leaves_no_hold(app, monkeypatch):
    """A 6060h the SDK refuses (01-11 is not CiA 402) holds nothing: the Net IO window's run on the node and the
    liveness check are not waived for it."""
    rec = _recorder(app, monkeypatch)
    _connect(app)
    app.access_level = 3
    win = app.minimaster
    win.send_frame("606#2F60600001000000")  # 6060h = 1 while RAM 01-11 = 6
    _until(app, lambda: rec.errors)
    assert not win.held and not app._controlled()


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


def _md_two_axes(multi, monkeypatch):
    import threading

    app = multi
    monkeypatch.setattr(app, "confirm", lambda *a, **k: True)
    for n in (6, 7):
        app.controller.transport.drives[n].ram[(1, 11)] = 2
        app.controller.nmt_start(n, confirm=True)
    page = app.md_window.page
    app.md_window.show()
    page.count.set("2")
    page._enable_rows()
    labels = dict(page.commands)
    for row, node in zip(page.rows, ("6", "7")):
        row["node"].set(node)
        row["cmd"].set(labels["JG"])
        row["d2"].set("10")
    page.limit.set("100")
    from dexmart_hmi import multidrive_window

    gate = threading.Event()  # after node 6's command is out, the send blocks until the test lets it go
    real = multidrive_window.send_row

    def send_then_wait(obj, row, stop=None):
        real(obj, row, stop)
        if row.node == 6:
            gate.wait(5)

    monkeypatch.setattr(multidrive_window, "send_row", send_then_wait)
    return app, page, gate


def _jg_sent(drive):
    return [v for _n, v in drive.rpdo_log if v.get((0x3051, 1)) == 10]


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
    real = c.set_velocity

    def lost(v, **kw):  # the reply to 60FFh = 0 is lost: the SDK blocks every later write
        if v == 0:
            raise SdoTimeoutError("60FFh timed out, result unknown")
        return real(v, **kw)

    monkeypatch.setattr(c, "set_velocity", lost)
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


FAST_SLOPE = 10**9  # per mille/s: the first step reaches the target


def _torque_guard(cia, monkeypatch, speed, slope=FAST_SLOPE, fail_at=None, target=100, run=0.3):
    """Runs Cia402Page._torque_guard here (not on its thread) against a shaft that turns at `speed` inc/s; the
    target goes back to 0 after `run` s. However it ends, 6071h must be 0 afterwards. fail_at: the position
    read that raises SdoTimeoutError. Returns (page, torques sent, error or None)."""
    app = cia.app
    drive = _ready(cia)
    page = _page(app)
    _enable_mode(cia, "pt")
    c = app.motor.cia402()
    t0 = time.monotonic()
    sent, reads = [], []
    send = c.set_torque

    def position():
        reads.append(1)
        if len(reads) == fail_at:
            raise SdoTimeoutError("6064h timed out")
        return int((time.monotonic() - t0) * speed)

    page.sent_at = []  # seconds since t0 of each torque sent
    page._tq_target, page._tq_running = target, True
    timer = threading.Timer(run, lambda: setattr(page, "_tq_target", 0))
    timer.start()
    try:
        with monkeypatch.context() as mp:
            mp.setattr(c, "position", position)
            mp.setattr(
                c,
                "set_torque",
                lambda v, confirm=False: (
                    sent.append(v),
                    page.sent_at.append(time.monotonic() - t0),
                    send(v, confirm=confirm),
                )[2],
            )
            page._torque_guard(app.motor, c, 100000, slope, app.stop_gen)
    finally:
        timer.cancel()
        error, page._stop_error = page._stop_error, None
        assert drive.od[(0x6071, 0)] == 0 and not page._tq_running
        words = list(drive.controlwords)
        page.do_disable_voltage()
        _until(app, lambda: not c.enabled)
    return page, sent, error and error[1], words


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


# ---- 2026-11-12 audit: the HMI in the hands of someone who does not know the code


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


def test_file_write_stopped_part_way_does_not_say_done(multi, monkeypatch):
    from dexmart.snapshot import Snapshot
    from dexmart_hmi.pages import FileWindow

    boxes = []
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda title, text, **k: True)
    monkeypatch.setattr("tkinter.messagebox.showinfo", lambda title, text, **k: boxes.append(("info", text)))
    monkeypatch.setattr(
        "tkinter.messagebox.showwarning", lambda title, text, **k: boxes.append(("warning", text))
    )
    part = [
        SimpleNamespace(id="01-04", status="written", error=""),
        SimpleNamespace(id="01-05", status="not_run", error=""),
    ]
    monkeypatch.setattr(multi.motor, "write_many", lambda *a, **k: part)
    old = multi.controller.transport.drives[6].eep[(1, 4)]
    window = FileWindow(multi, "other.json", {"eep": Snapshot("eep", {"01-04": old + 1})})
    window.write_all()
    _until(multi, lambda: boxes)
    assert boxes[-1][0] == "warning" and "一部分" in boxes[-1][1] and "未執行 1 列" in boxes[-1][1]
    window.destroy()


def test_mit_holds_a_measured_position_outside_the_slider_range(multi):
    page = multi.mit.page
    page._held_pos = 12.3
    page.vars["pos"].set(12.3)
    assert page._target()[0] == 12.3  # Enable or 目前位置當目標 put it there: holding is not a move
    page.vars["pos"].set(12.4)
    with pytest.raises(ValueError):
        page._target()


def test_help_opens_the_manual(app, monkeypatch):
    opened = []
    monkeypatch.setattr("webbrowser.open", lambda url: opened.append(url))
    app.open_manual()  # from source: docs/manual
    assert opened and opened[0].startswith("file://") and opened[0].endswith("DexmartHMI-Manual.pdf")


def test_a_second_hmi_is_told_apart_by_the_lock_file(app):
    from dexmart_hmi import theme

    first = theme.instance_lock()
    assert first not in (True, False) and theme.instance_lock() is False
    first.close()
    second = theme.instance_lock()
    assert second not in (True, False)
    second.close()


def test_a_status_note_is_not_replaced_by_the_next_good_poll(app):
    from dexmart_hmi.worker import FINE, TIME_OUT

    _connect(app)
    app.note("型號取自連線設定")
    app._set_status(FINE, None)
    assert app.status_label.cget("text") == "型號取自連線設定"
    app._set_status(TIME_OUT, None)  # a fault always shows
    assert app.status_label.cget("text") != "型號取自連線設定"
    app.note("x")
    app._note_until = 0.0  # the hold ran out
    app._set_status(FINE, None)
    assert app.status_label.cget("text") == "連線正常"


def test_access_level_0_hides_engineer_parameters_until_the_password(app, monkeypatch):
    from dexmart_hmi.app import AdvancedDialog

    warned = []
    monkeypatch.setattr("tkinter.messagebox.showwarning", lambda title, text, **k: warned.append(text))
    _connect(app)
    params = app.pages["params"]
    _until(app, lambda: params.values.get("ram", {}).get("01-11") == 6, 10.0)
    assert app.motor.catalog["01-01"].lv == "1" and app.motor.catalog["01-11"].lv == "0"
    assert params.tree.set("01-01", "name") == "-" and params.tree.set("01-11", "name") != "-"
    params.edit("01-01")  # no keypad: a box says where the password goes
    calcs = [w for w in app.winfo_children() if type(w).__name__ == "CalcDialog"]
    assert "存取等級 3" in warned[-1] and not calcs
    asked, close = [], [False]
    monkeypatch.setattr(
        "tkinter.messagebox.askyesno", lambda title, text, **k: asked.append(text) or close[0]
    )
    dialog = AdvancedDialog(app, app)
    assert len(dialog.tools) == 5 and dialog.model_box.get() == "Auto" and dialog.version_box.get() == "V0100"
    dialog.password.set("224")
    dialog._unlock()  # as A_HMI: a wrong password is level 0, and the box asks whether to close
    assert app.access_level == 0 and "存取等級已設為 0" in asked[-1] and dialog.winfo_exists()
    _until(app, lambda: _drive(app).access_level == 0)  # as A_HMI, the level also goes to the drive
    dialog.password.set("225")
    dialog._unlock()
    assert app.access_level == 3 and dialog.level_text.cget("text") == "3" and "存取等級 3" in app.title()
    _until(app, lambda: _drive(app).access_level == 3)
    assert params.tree.set("01-01", "name") == app.motor.catalog["01-01"].name
    assert (
        str(params.tree.set("01-11", "ram")) == "6"
    )  # the values are still there after the rows were rebuilt
    dialog._unlock()  # an empty password locks again
    assert app.access_level == 0 and app.title() == "Dexmart HMI" and params.tree.set("01-01", "name") == "-"
    close[0] = True
    dialog.password.set("225")
    dialog._unlock()  # answering yes closes 進階設定
    assert app.access_level == 3 and not dialog.winfo_exists()


def test_access_level_0_leaves_engineer_parameters_out_of_a_file_write(multi, monkeypatch):
    from dexmart.snapshot import Snapshot
    from dexmart_hmi.pages import FileWindow

    asked = []
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda title, text, **k: asked.append(text) or True)
    monkeypatch.setattr("tkinter.messagebox.showinfo", lambda *a, **k: None)
    drive = multi.controller.transport.drives[6]
    old, calibration = drive.eep[(1, 4)], drive.eep[(1, 23)]
    snap = Snapshot("eep", {"01-04": old + 1, "01-23": calibration + 5})
    window = FileWindow(multi, "other.json", {"eep": snap})
    assert window.tree.set("01-23", "name") == "-"
    warned = []
    monkeypatch.setattr("tkinter.messagebox.showwarning", lambda title, text, **k: warned.append(text))
    window.tree.selection_set("01-23")
    window._write_one(None)  # a double click on the row: refused as on the parameter page
    _pump(multi, 0.5)
    assert "存取等級 3" in warned[-1] and len(asked) == 0 and drive.eep[(1, 23)] == calibration
    window.write_all()
    _until(multi, lambda: drive.eep[(1, 4)] == old + 1)
    _pump(multi, 0.5)
    assert "工程級參數 1 個不會寫入" in asked[0] and drive.eep[(1, 23)] == calibration
    assert multi.locked_ids(multi.motor.catalog) >= {"01-01", "01-23", "07-21"}
    multi.set_access_level(3)
    assert not multi.locked_ids(multi.motor.catalog)
    assert window.tree.set("01-23", "name") == multi.motor.catalog["01-23"].name  # the open window follows
    window.destroy()


def test_a_reserved_row_is_written_from_the_keypad_and_the_file_window_at_access_level_3_only(
    multi, monkeypatch
):
    """06-27 is reserved and unnamed in OMS2MD1 V0100 (the PJI106 holds 50, Max 99). Level 0 refuses it as an
    engineer row."""
    from dexmart.snapshot import Snapshot
    from dexmart_hmi.pages import FileWindow

    asked, warned, errors = [], [], []
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda title, text, **k: asked.append(text) or True)
    monkeypatch.setattr("tkinter.messagebox.showwarning", lambda title, text, **k: warned.append(text))
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda title, text, **k: errors.append(text))
    monkeypatch.setattr("tkinter.messagebox.showinfo", lambda *a, **k: None)
    drive = multi.controller.transport.drives[6]
    drive.max[(6, 27)], drive.eep[(6, 27)], drive.ram[(6, 27)] = 99, 0, 0
    old = drive.eep[(1, 4)]

    def keypads():
        return [w for w in multi.winfo_children() if type(w).__name__ == "CalcDialog"]

    params = multi.pages["params"]
    params.edit("06-27")
    assert "存取等級 3" in warned[-1] and not keypads()
    window = FileWindow(multi, "other.json", {"eep": Snapshot("eep", {"01-04": old + 1, "06-27": 50})})
    window.tree.selection_set("06-27")
    window._write_one(None)
    _pump(multi, 0.5)
    assert len(warned) == 2 and "存取等級 3" in warned[-1] and not asked
    window.write_all()
    _until(multi, lambda: drive.eep[(1, 4)] == old + 1)
    _pump(multi, 0.5)
    assert "參數檔標為保留的參數 1 個不會寫入" in asked[0] and drive.eep[(6, 27)] == 0
    multi.set_access_level(3)
    params.edit("06-27")
    (keypad,) = keypads()
    keypad.target.set("ram")
    keypad.display.set("50")
    keypad._ok()
    _until(multi, lambda: drive.ram[(6, 27)] == 50)
    drive.eep[(1, 4)] = old
    window.write_all()
    _until(multi, lambda: drive.eep[(1, 4)] == old + 1)
    _pump(multi, 0.5)
    assert "參數檔標為保留的參數 1 個不會寫入" in asked[-1] and drive.eep[(6, 27)] == 0
    window.tree.selection_set("06-27")
    window._write_one(None)
    _until(multi, lambda: drive.eep[(6, 27)] == 50)
    assert len(warned) == 2 and not errors
    window.destroy()


@pytest.mark.parametrize("moment", ["during the confirm", "waiting in the worker"])
def test_file_window_writes_no_row_the_drives_new_parameter_file_reserves(app, copy_bus, monkeypatch, moment):
    """06-27 is named in OMS2MD1 V0101 and reserved in V0100."""
    import threading

    from dexmart.snapshot import Snapshot
    from dexmart_hmi.pages import FileWindow

    drive = copy_bus.connect("6", firmware={6: V101})[6]
    drive.max[(6, 27)] = 99
    app.set_access_level(3)
    m = app.motor
    old = drive.eep[(1, 4)]
    release = threading.Event()

    def confirm(_title, _text, **_k):
        if moment == "during the confirm":
            m.use_driver_file(("OMS2", "MD1", 100))
        else:
            app.worker.submit(release.wait)
            app.run(lambda: m.use_driver_file(("OMS2", "MD1", 100)))
            app.after(200, release.set)
        return True

    monkeypatch.setattr("tkinter.messagebox.askyesno", confirm)
    window = FileWindow(app, "other.json", {"eep": Snapshot("eep", {"01-04": old + 1, "06-27": 50})})
    mark = len(app.controller.transport.sent)
    try:
        window.write_all()
        busy = ("讀取驅動器並備份中…", "進行中，請耐心等待…")
        _until(app, lambda: m.forced_file is not None and window.status.cget("text") not in busy, 30.0)
        _pump(app, 0.5)
    finally:
        release.set()
    assert not _downloads(app, 6, mark) and (drive.eep[(1, 4)], drive.eep[(6, 27)]) == (old, 0)
    assert "未寫入" in window.status.cget("text")
    window.destroy()


def test_clearing_history_needs_no_access_level_as_in_a_hmi(app, monkeypatch):
    cleared = []
    monkeypatch.setattr(app, "confirm", lambda *a, **k: True)
    _connect(app)
    m = app.motor
    for name in ("clear_alarm_history", "clear_com_error_history", "clear_error_history"):
        monkeypatch.setattr(m, name, lambda name=name, **k: cleared.append(name))
    assert app.access_level == 0
    app.pages["monitor"].clear_history("alarm")
    _until(app, lambda: len(cleared) == 2)
    assert cleared == ["clear_alarm_history", "clear_error_history"]
    app.pages["monitor"].clear_history("com")
    _until(app, lambda: len(cleared) == 3)
    assert cleared[-1] == "clear_com_error_history"


def test_a_drive_without_a_ddi2_is_named_as_not_controllable(app, monkeypatch):
    import json
    from dataclasses import replace

    from dexmart import MockDrive
    from dexmart_hmi import app as app_mod
    from dexmart_hmi import theme

    monkeypatch.setattr(app_mod, "_mock_drives", lambda nodes: [MockDrive(6), MockDrive(7)])
    app.settings.update(nodes="6,7")
    _connect(app)
    known, no_ddi2 = app.controller.motors[6], app.controller.motors[7]
    no_ddi2._driver = replace(no_ddi2.driver, has_ddi2=False)
    assert known.control_allowed and not no_ddi2.control_allowed
    app.select_axis(7)
    _pump(app, 0.5)
    assert "不可控制" in app.conn_text.cget("text")
    app.save()
    saved = json.loads(theme._settings_path().read_text(encoding="utf-8"))["connection"]
    assert "drive_model" not in saved and "model" not in saved


def test_connection_dialog_has_no_model_field(app):
    from dexmart_hmi.app import ConnectDialog

    dialog = ConnectDialog(app, app.settings)
    dialog._ok()
    assert dialog.result and "model" not in dialog.result


def _search_dialog(app, backend="mock"):
    import dexmart_hmi.app as hmi_app

    return hmi_app.ConnectDialog(app, {**app.settings, "backend": backend})


@pytest.fixture
def mock_search(monkeypatch):
    """Mock drives in place of adapters, with next to no wait for an answer that does not come. The drive on
    both mock backends answers only at the link set here (4800 baud and 33333 bit/s are not in the lists)."""
    import dexmart_hmi.app as hmi_app

    monkeypatch.setattr(hmi_app, "SCAN_WAIT", 0.02)
    monkeypatch.setattr("dexmart.transport.modbus_serial.probe_seconds", lambda baud, ascii: 0.0)

    def link(**kw):
        monkeypatch.setattr(hmi_app, "MOCK_LINK", hmi_app.MockLink(**{"bitrate": 33_333, "baud": 4800, **kw}))

    link()
    yield link
    hmi_app.close_probes()


def test_connection_dialog_searches_on_a_thread_and_stays_open_meanwhile(app, monkeypatch):
    """The scan took up to 3.2 s per channel on the Tk thread: the dialog did not repaint. It may not close
    while the search holds an adapter; its button reads 停止 meanwhile."""
    import dexmart_hmi.app as hmi_app

    go, shown = threading.Event(), []
    monkeypatch.setattr(
        hmi_app, "probe_attempt", lambda a, base: go.wait(10) and ([6] if a.backend == "mock" else [])
    )
    monkeypatch.setattr("tkinter.messagebox.showinfo", lambda title, text, **k: shown.append(text))
    dialog = _search_dialog(app)
    _chooser_driver(dialog, hmi_app, [], 0)
    dialog._search_clicked()
    _pump(app, 0.2)  # the window keeps running while the search waits
    assert dialog._searching and dialog.search_button.cget("text") == "停止" and not shown
    assert "搜尋中：" in dialog.note.cget("text")
    dialog._ok()
    dialog.destroy()
    dialog.tk.eval(dialog.protocol("WM_DELETE_WINDOW"))
    assert dialog.winfo_exists() and dialog.result is None
    go.set()
    _until(app, lambda: dialog.result is not None)
    assert dialog.result["backend"] == "mock" and dialog.connect_requested and not shown
    assert not dialog.winfo_exists()


def test_search_found_at_a_non_default_bitrate_fills_the_form_and_connects(app, mock_search, monkeypatch):
    import dexmart_hmi.app as hmi_app

    mock_search(bitrate=250_000)
    real, made = hmi_app.ConnectDialog, []

    def dialog_that_searches(master, settings, failed=None):
        dialog = real(master, settings)
        made.append(dialog)
        _chooser_driver(dialog, hmi_app, [], 0)
        dialog.after(50, dialog._search_clicked)
        return dialog

    monkeypatch.setattr(hmi_app, "ConnectDialog", dialog_that_searches)
    app.edit_settings()  # returns when the operator has pressed OK in the chooser
    assert made[0].result["bitrate"] == 250_000 and made[0].result["backend"] == "mock"
    assert app.settings["bitrate"] == 250_000
    _until(app, lambda: app.motor is not None)
    assert app.connected_with["bitrate"] == 250_000


def test_search_found_on_uart_fills_baud_and_protocol(app, mock_search):
    import dexmart_hmi.app as hmi_app

    mock_search(baud=57600, protocol="ascii")
    dialog = _search_dialog(app, "mock-uart")
    _chooser_driver(dialog, hmi_app, [], 0)
    dialog._search_clicked()
    _until(app, lambda: dialog.result is not None, 30)
    r = dialog.result
    assert (r["backend"], r["baud"], r["protocol"], r["slave"], r["rs485"]) == (
        "mock-uart",
        57600,
        "ascii",
        255,
        True,
    )
    assert (r["bytesize"], r["parity"], r["stopbits"]) == (8, "N", 1) and dialog.connect_requested


@pytest.mark.parametrize(("selected", "other"), [("gs_usb", "uart"), ("uart", "gs_usb")])
def test_the_search_button_probes_only_the_interface_selected(app, monkeypatch, selected, other):
    import dexmart_hmi.app as hmi_app
    from dexmart_hmi import detect

    monkeypatch.setattr(hmi_app.sys, "platform", "win32")
    monkeypatch.setattr(
        detect,
        "channels",
        lambda backend, **k: (
            [detect.Channel("COM5", "COM5  HC-06")] if backend == "uart" else [detect.Channel("0", "0")]
        ),
    )
    probed, shown = [], []
    monkeypatch.setattr(hmi_app, "probe_attempt", lambda a, base: probed.append(a.backend) or [])
    monkeypatch.setattr("tkinter.messagebox.showinfo", lambda title, text, **k: shown.append(text))
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda title, text, **k: shown.append(text) and False)
    dialog = hmi_app.ConnectDialog(app, {**app.settings, "backend": "mock"})
    dialog.vars["backend"].set(selected)
    dialog._search_clicked()
    _until(app, lambda: shown, 30)
    assert probed and selected in probed and other not in probed
    dialog.destroy()


def _chooser_driver(dialog, hmi_app, seen, row):
    dialog.master.deiconify()  # a transient of a withdrawn window is withdrawn too: the chooser would never show
    dialog.deiconify()

    def pick():
        boxes = [w for w in dialog.winfo_children() if isinstance(w, hmi_app.FoundChooser)]
        if not boxes:
            dialog.after(20, pick)
            return
        box = boxes[0]
        if not box.winfo_viewable():  # theme.modal is still waiting for it to appear
            dialog.after(20, pick)
            return
        seen.extend(box.listbox.get(0, "end"))
        if row is None:
            box.destroy()
            return
        box.listbox.selection_clear(0, "end")
        box.listbox.selection_set(row)
        box.ok_button.invoke()

    dialog.after(20, pick)


def test_search_with_several_finds_asks_which_one(app, mock_search, monkeypatch):
    import dexmart_hmi.app as hmi_app
    from dexmart_hmi.detect import Channel

    mock_search(bitrate=None)
    monkeypatch.setattr(
        hmi_app.detect, "channels", lambda backend, **k: [Channel("0", "0  CH0"), Channel("1", "1  CH1")]
    )
    dialog, seen = _search_dialog(app), []
    _chooser_driver(dialog, hmi_app, seen, 1)
    dialog._search_clicked()
    _until(app, lambda: dialog.result is not None, 30)
    assert len(seen) == 2 and all(line.endswith("Node 6") for line in seen)
    assert dialog.result["backend"] == "mock" and dialog.result["channel"] == "1"


def _gs_usb_adapters(app, monkeypatch, channels=("0", "1"), dead=("0",), drive_rate=None):
    """Windows 2026-11-30: gs_usb adapters where the `dead` ones are not on the motor bus (every send fails, as
    python-can raises "The message could not be sent") and every other one has drive 6, answering only at
    drive_rate (None: any rate; 33_333: never). The saved link is channel 0 at 1 Mbps. Returns the transports
    opened, by channel."""
    import dexmart_hmi.app as hmi_app
    from dexmart import Controller, MockDrive
    from dexmart.transport import WriteTimeoutError
    from dexmart.transport.mock import MockTransport
    from dexmart_hmi import detect

    monkeypatch.setattr(hmi_app, "SCAN_WAIT", 0.02)
    monkeypatch.setattr(
        detect,
        "channels",
        lambda backend, **k: (
            [detect.Channel(c, f"{c}  SN A{c}  USB2CAN") for c in channels] if backend == "gs_usb" else []
        ),
    )
    opened: dict[str, list] = {c: [] for c in channels}

    def pycan(cls, interface, channel, bitrate, **kwargs):
        drive = MockDrive(6)
        drive.bitrate = drive_rate
        transport = MockTransport([drive], bitrate=bitrate)
        transport.tries = 0
        send = transport.send

        def counted(frame, transport=transport, send=send, dead=channel in dead):
            transport.tries += 1
            if dead:
                raise WriteTimeoutError("The message could not be sent")
            send(frame)

        transport.send = counted
        opened[channel].append(transport)
        return cls(transport, **kwargs)

    monkeypatch.setattr(Controller, "pycan", classmethod(pycan))
    app.settings.update(backend="gs_usb", channel="0", nodes="6", bitrate=1_000_000)
    app.deiconify()  # a transient of a withdrawn window is withdrawn too: the chooser would never show
    real = hmi_app.ConnectDialog

    def dialog(master, settings, failed=None):
        made = real(master, settings, failed)
        _chooser_driver(made, hmi_app, [], 0)
        return made

    monkeypatch.setattr(hmi_app, "ConnectDialog", dialog)
    return opened


def test_a_gs_usb_channel_off_the_motor_bus_searches_and_offers_the_other_channel(app, monkeypatch):
    """✔ on the adapter that is not on the motor bus: the search finds the drive on the other adapter, and only
    the operator's OK in the chooser connects (a search never connects by itself)."""
    opened = _gs_usb_adapters(app, monkeypatch)
    errors = []
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda title, text, **k: errors.append(text))
    app.connect()
    _until(app, lambda: app.motor is not None, 30)
    assert app.connected_with["channel"] == "1" and app.settings["channel"] == "1"
    assert errors == []
    assert opened["0"] and all(t.closed for t in opened["0"])
    from dexmart_hmi import theme

    _connect, *searched = opened["0"]
    assert len(searched) == len(theme.BITRATES) and all(t.tries == 3 for t in searched)
    app.disconnect()
    _until(app, lambda: app.controller is None)


def test_a_gs_usb_connect_no_node_answers_searches_the_other_bitrates(app, monkeypatch):
    """One adapter, drive at 500 kbit/s, saved 1 Mbps: the open works, no node answers, the search finds it."""
    _gs_usb_adapters(app, monkeypatch, channels=("0",), dead=(), drive_rate=500_000)
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda *a, **k: pytest.fail("no error box"))
    app.connect()
    _until(app, lambda: app.motor is not None, 30)
    assert app.connected_with["bitrate"] == 500_000 and app.connected_with["channel"] == "0"
    app.disconnect()
    _until(app, lambda: app.controller is None)


def _failed_search_errors(monkeypatch):
    errors = []

    def show(title, text, parent=None, **k):
        errors.append(text)
        parent.after(10, parent.destroy)

    monkeypatch.setattr("tkinter.messagebox.showerror", show)
    return errors


def test_a_search_after_a_failed_connect_that_finds_nothing_shows_the_connect_error(app, monkeypatch):
    _gs_usb_adapters(app, monkeypatch, drive_rate=33_333)
    errors = _failed_search_errors(monkeypatch)
    app.connect()
    _until(app, lambda: errors and not app._connecting, 30)
    assert len(errors) == 1 and "CAN send failed" in errors[0]
    assert "可能選到沒接馬達匯流排的通道" in errors[0] and app.controller is None


def test_with_one_adapter_the_wrong_channel_line_is_left_out(app, monkeypatch):
    _gs_usb_adapters(app, monkeypatch, channels=("0",))
    errors = _failed_search_errors(monkeypatch)
    app.connect()
    _until(app, lambda: errors and not app._connecting, 30)
    assert len(errors) == 1 and "CAN send failed" in errors[0] and "可能選到" not in errors[0]


def test_after_the_search_for_a_failed_connect_the_dialog_searches_as_usual(app, monkeypatch):
    """The dialog stays open after the gs_usb search found nothing: the operator's own 自動搜尋 goes through
    the interface the operator selected and does not repeat the old connect error."""
    from dexmart_hmi import search

    _gs_usb_adapters(app, monkeypatch, drive_rate=33_333)
    errors, shown, searched = [], [], []
    plan = search.plan

    def recorded(backends, *a, **k):
        searched.append(list(backends))
        return plan(backends, *a, **k)

    def operator_searches_uart(dialog):
        dialog.vars["backend"].set("uart")
        dialog._search_clicked()

    def error(title, text, parent=None, **k):
        errors.append(text)
        parent.after(10, (lambda: operator_searches_uart(parent)) if len(errors) == 1 else parent.destroy)

    def info(title, text, parent=None, **k):
        shown.append(text)
        parent.after(10, parent.destroy)

    monkeypatch.setattr(search, "plan", recorded)
    monkeypatch.setattr("tkinter.messagebox.showerror", error)
    monkeypatch.setattr("tkinter.messagebox.showinfo", info)
    app.connect()
    _until(app, lambda: (shown or len(errors) > 1) and not app._connecting, 30)
    assert len(errors) == 1 and "CAN send failed" in errors[0]
    assert shown[0].startswith("沒有通道找到驅動器。")
    assert searched == [["gs_usb"], ["uart"]]


def _cancel_the_chooser(monkeypatch, hmi_app):
    """The operator cancels the chooser. Returns the lines it listed."""
    seen = []

    def cancel(box):
        seen.extend(box.listbox.get(0, "end"))
        box.destroy()

    monkeypatch.setattr(hmi_app.FoundChooser, "choose", cancel)
    return seen


def test_a_cancelled_chooser_after_a_failed_connect_does_not_say_nothing_was_found(app, monkeypatch):
    """Every find was a candidate and the operator cancelled the chooser: the connect error comes without the
    line that the search found no drive."""
    import dexmart_hmi.app as hmi_app
    from dexmart_hmi import search

    _gs_usb_adapters(app, monkeypatch)
    seen = _cancel_the_chooser(monkeypatch, hmi_app)
    monkeypatch.setattr(hmi_app, "probe_attempt", lambda a, base: search.Found(a, (), 9, candidate=True))
    errors = _failed_search_errors(monkeypatch)
    app.connect()
    _until(app, lambda: errors and not app._connecting, 30)
    assert seen and len(errors) == 1 and "CAN send failed" in errors[0] and "可能選到" not in errors[0]


def test_a_cancelled_chooser_with_a_drive_after_a_failed_connect_shows_no_error(app, monkeypatch):
    """The chooser listed Node 6 on the other channel and the operator cancelled it: no box follows."""
    import dexmart_hmi.app as hmi_app

    real = hmi_app.ConnectDialog
    _gs_usb_adapters(app, monkeypatch)
    seen = _cancel_the_chooser(monkeypatch, hmi_app)

    def close_after_the_chooser(made):
        if seen:
            made.after(200, made.destroy)
        else:
            made.after(20, lambda: close_after_the_chooser(made))

    def dialog(master, settings, failed=None):
        made = real(master, settings, failed)
        close_after_the_chooser(made)
        return made

    monkeypatch.setattr(hmi_app, "ConnectDialog", dialog)
    errors = []
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda title, text, **k: errors.append(text))
    app.connect()
    _until(app, lambda: seen and not app._connecting and app.controller is None, 30)
    _pump(app, 0.3)
    assert seen[0].endswith("Node 6") and errors == []


def test_a_search_after_a_failed_connect_that_ends_at_once_still_connects_the_pick(app, monkeypatch):
    """The search's worker ended before the dialog's first poll, so the chooser opened inside
    ConnectDialog.__init__, the pick destroyed the dialog and edit_settings never connected."""
    import dexmart_hmi.app as hmi_app

    class Instant(threading.Thread):
        def start(self):
            if self.name == "hmi-search":
                self.run()
            else:
                super().start()

    def pick_the_first(box):
        picked = box.found[0]
        box.destroy()
        return picked

    real = hmi_app.ConnectDialog
    _gs_usb_adapters(app, monkeypatch)
    monkeypatch.setattr(hmi_app, "ConnectDialog", real)
    monkeypatch.setattr(hmi_app, "threading", SimpleNamespace(Thread=Instant, Event=threading.Event))
    monkeypatch.setattr(hmi_app.FoundChooser, "choose", pick_the_first)
    errors = []
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda title, text, **k: errors.append(text))
    app.connect()
    _until(app, lambda: app.motor is not None, 30)
    assert app.connected_with["channel"] == "1" and errors == []
    app.disconnect()
    _until(app, lambda: app.controller is None)


def test_the_not_found_line_counts_the_gs_usb_channels_searched_not_the_list_shown(app, monkeypatch):
    """One gs_usb adapter searched; by the time the error box opens the dialog shows UART with two ports: the
    error must not say other gs_usb channels were searched."""
    import dexmart_hmi.app as hmi_app
    from dexmart_hmi import detect

    _gs_usb_adapters(app, monkeypatch, channels=("0",))
    gs_usb = detect.channels
    monkeypatch.setattr(
        detect,
        "channels",
        lambda backend, **k: (
            [detect.Channel(p, p) for p in ("COM3", "COM4")] if backend == "uart" else gs_usb(backend, **k)
        ),
    )
    made = hmi_app.ConnectDialog

    def dialog(master, settings, failed=None):
        d = made(master, settings, failed)
        d.vars["backend"].set("uart")
        return d

    monkeypatch.setattr(hmi_app, "ConnectDialog", dialog)
    errors = _failed_search_errors(monkeypatch)
    app.connect()
    _until(app, lambda: errors and not app._connecting, 30)
    assert len(errors) == 1 and "CAN send failed" in errors[0] and "可能選到" not in errors[0]


def test_a_socketcan_connect_error_does_not_start_a_search(app, monkeypatch):
    import dexmart_hmi.app as hmi_app

    def fail(*a, **k):
        raise TransportError("CAN send failed: No buffer space available")

    monkeypatch.setattr(hmi_app, "_open_controller", fail)
    monkeypatch.setattr(hmi_app, "ConnectDialog", lambda *a, **k: pytest.fail("no search on socketcan"))
    errors = []
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda title, text, **k: errors.append(text))
    app.settings.update(backend="socketcan", channel="can0")
    app.connect()
    _until(app, lambda: errors)
    assert "可能選到" not in errors[0]


def test_cancelling_the_chooser_leaves_the_dialog_open(app, mock_search):
    import dexmart_hmi.app as hmi_app

    mock_search(bitrate=None, baud=None)
    dialog, seen = _search_dialog(app), []
    _chooser_driver(dialog, hmi_app, seen, None)
    dialog._search_clicked()
    _until(app, lambda: len(seen) == 1 and not dialog._searching, 30)
    _pump(app, 0.1)
    assert dialog.winfo_exists() and dialog.result is None and not dialog.connect_requested
    dialog.destroy()


def test_a_can_search_that_finds_nothing_lists_the_rates_tried_and_asks_nothing(
    app, mock_search, monkeypatch
):
    asked, shown = [], []
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda title, text, **k: asked.append(text) and False)
    monkeypatch.setattr("tkinter.messagebox.showinfo", lambda title, text, **k: shown.append(text))
    dialog = _search_dialog(app)
    dialog._search_clicked()
    _until(app, lambda: shown, 30)
    assert shown[0].startswith("沒有通道找到驅動器。") and "已試：1M, 500K, 250K, 125K, 100K" in shown[0]
    assert "RTU" not in shown[0] and not asked
    dialog.destroy()


def test_a_uart_search_that_finds_nothing_lists_what_it_tried_and_offers_the_rest(
    app, mock_search, monkeypatch
):
    asked, shown = [], []
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda title, text, **k: asked.append(text) and False)
    monkeypatch.setattr("tkinter.messagebox.showinfo", lambda title, text, **k: shown.append(text))
    dialog = _search_dialog(app, "mock-uart")
    dialog._search_clicked()
    _until(app, lambda: asked, 30)
    text = asked[0]
    assert text.startswith("沒有通道找到驅動器。")
    assert "1M" not in text
    assert (
        "已試：RTU／ASCII，鮑率 230400, 115200, 57600, 38400, 19200, 9600，格式 8N1 等 12 種，站號 1-32, 255"
        in text
    )
    assert "站號 33～254 還沒有搜尋" in text and "分鐘" in text
    assert dialog.winfo_exists() and dialog.result is None and not dialog._searching and not shown
    assert dialog.search_button.cget("text") == "自動搜尋" and dialog.search_button.instate(["!disabled"])
    dialog.destroy()


def test_search_goes_on_to_the_other_slave_ids_when_asked_and_finds_the_drive(app, mock_search, monkeypatch):
    import dexmart_hmi.app as hmi_app

    mock_search(baud=19200, protocol="rtu", slave=200)
    asked = []
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda title, text, **k: asked.append(text) or True)
    dialog = _search_dialog(app, "mock-uart")
    _chooser_driver(dialog, hmi_app, [], 0)
    dialog._search_clicked()
    _until(app, lambda: dialog.result is not None, 60)
    r = dialog.result
    assert len(asked) == 1 and (r["backend"], r["baud"], r["slave"], r["rs485"]) == (
        "mock-uart",
        19200,
        200,
        True,
    )
    assert dialog.connect_requested


def test_a_second_search_that_finds_nothing_does_not_ask_again(app, mock_search, monkeypatch):
    asked, shown = [], []
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda title, text, **k: asked.append(text) or True)
    monkeypatch.setattr("tkinter.messagebox.showinfo", lambda title, text, **k: shown.append(text))
    dialog = _search_dialog(app, "mock-uart")
    dialog._search_clicked()
    _until(app, lambda: shown, 60)
    assert len(asked) == 1 and "站號 33-254" in shown[0] and not dialog._searching
    dialog.destroy()


def test_search_finds_a_drive_with_parity_and_a_changed_slave_id(app, mock_search):
    import dexmart_hmi.app as hmi_app

    mock_search(baud=9600, protocol="ascii", line=(7, "E", 1), slave=12)
    dialog = _search_dialog(app, "mock-uart")
    _chooser_driver(dialog, hmi_app, [], 0)
    dialog._search_clicked()
    _until(app, lambda: dialog.result is not None, 60)
    r = dialog.result
    assert (r["baud"], r["protocol"], r["bytesize"], r["parity"], r["stopbits"], r["slave"]) == (
        9600,
        "ascii",
        7,
        "E",
        1,
        12,
    )


def test_stop_ends_the_search_between_two_attempts(app, monkeypatch):
    import dexmart_hmi.app as hmi_app

    go, calls, shown = threading.Event(), [], []

    def probe(a, base):
        calls.append(a)
        go.wait(10)
        return []

    monkeypatch.setattr(hmi_app, "probe_attempt", probe)
    monkeypatch.setattr("tkinter.messagebox.showinfo", lambda title, text, **k: shown.append(text))
    dialog = _search_dialog(app)
    dialog._search_clicked()
    _until(app, lambda: calls)
    dialog._search_clicked()
    assert dialog.search_button.instate(["disabled"])
    go.set()
    _until(app, lambda: not dialog._searching)
    assert len(calls) == 1 and not shown and dialog.note.cget("text") == "已停止"
    assert dialog.search_button.cget("text") == "自動搜尋" and dialog.search_button.instate(["!disabled"])
    dialog.destroy()
    assert not dialog.winfo_exists()


def test_the_search_closes_its_ports_before_the_dialog_acts_on_the_result(app, monkeypatch):
    """Windows opens a COM port exclusively, and a new search's probes could be closed by the old thread."""
    import dexmart_hmi.app as hmi_app

    closing, go, shown = threading.Event(), threading.Event(), []

    def slow_close():
        closing.set()
        go.wait(10)

    monkeypatch.setattr(hmi_app, "probe_attempt", lambda a, base: [])
    monkeypatch.setattr(hmi_app, "close_probes", slow_close)
    monkeypatch.setattr("tkinter.messagebox.showinfo", lambda title, text, **k: shown.append(text))
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda title, text, **k: shown.append(text) and False)
    dialog = _search_dialog(app)
    dialog._search_clicked()
    _until(app, closing.is_set, 30)
    _pump(app, 0.3)
    assert dialog._searching and dialog.search_button.cget("text") == "停止" and not shown
    go.set()
    _until(app, lambda: not dialog._searching, 30)
    assert shown
    dialog.destroy()


def test_a_search_that_fails_closes_its_ports_and_still_reports_the_error(app, monkeypatch):
    import dexmart_hmi.app as hmi_app
    from dexmart_hmi import search

    order, shown = [], []

    def broken(*args, **kw):
        order.append("run")
        raise RuntimeError("plan broke")

    monkeypatch.setattr(search, "run", broken)
    monkeypatch.setattr(hmi_app, "close_probes", lambda: order.append("close"))
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda title, text, **k: shown.append(text))
    dialog = _search_dialog(app)
    dialog._search_clicked()
    _until(app, lambda: shown, 30)
    assert order == ["run", "close"] and "plan broke" in shown[0]
    assert not dialog._searching
    dialog.destroy()


def test_no_deep_search_is_offered_when_no_serial_channel_opened(app, mock_search, monkeypatch):
    import dexmart_hmi.app as hmi_app

    asked, shown = [], []

    def probe(a, base):
        if a.uart:
            raise OSError("cannot open serial port: busy")
        return []

    monkeypatch.setattr(hmi_app, "probe_attempt", probe)
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda title, text, **k: asked.append(text) or False)
    monkeypatch.setattr("tkinter.messagebox.showinfo", lambda title, text, **k: shown.append(text))
    dialog = _search_dialog(app, "mock-uart")
    dialog._search_clicked()
    _until(app, lambda: shown or asked, 30)
    assert not asked and shown[0].startswith("沒有通道找到驅動器。") and "busy" in shown[0]
    assert "33" not in shown[0]
    dialog.destroy()


def test_the_deep_search_runs_only_on_the_channels_that_opened(app, mock_search, monkeypatch):
    import dexmart_hmi.app as hmi_app
    from dexmart_hmi import search
    from dexmart_hmi.detect import Channel

    deep = []

    def probe(a, base):
        if a.stage == search.DEEP_STAGE:
            deep.append(a.channel)
        if a.channel == "/dev/ttyBAD":
            raise OSError("busy")
        return []

    real = hmi_app.detect.channels

    def channels(backend):
        found = real(backend)
        return [*found, Channel("/dev/ttyBAD", "bad")] if backend == "mock-uart" else found

    monkeypatch.setattr(hmi_app, "probe_attempt", probe)
    monkeypatch.setattr(hmi_app.detect, "channels", channels)
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda title, text, **k: True)
    monkeypatch.setattr("tkinter.messagebox.showinfo", lambda title, text, **k: None)
    dialog = _search_dialog(app, "mock-uart")
    dialog._search_clicked()
    _until(app, lambda: deep and not dialog._searching, 60)
    assert set(deep) == {"mock"}
    dialog.destroy()


def test_the_deep_search_keeps_to_the_first_search_after_the_interface_changes(app, mock_search, monkeypatch):
    import dexmart_hmi.app as hmi_app
    from dexmart_hmi import search

    deep, shown = [], []

    def probe(a, base):
        if a.stage == search.DEEP_STAGE:
            deep.append((a.backend, a.channel))
        return []

    def agree(title, text, **k):
        dialog.vars["backend"].set("mock")
        return True

    monkeypatch.setattr(hmi_app, "probe_attempt", probe)
    monkeypatch.setattr("tkinter.messagebox.askyesno", agree)
    monkeypatch.setattr("tkinter.messagebox.showinfo", lambda title, text, **k: shown.append(text))
    dialog = _search_dialog(app, "mock-uart")
    dialog._search_clicked()
    _until(app, lambda: shown, 60)
    assert set(deep) == {("mock-uart", "mock")}
    assert "找不到可搜尋的通道" not in shown[-1]
    dialog.destroy()


def _candidate_probe(monkeypatch, hmi_app):
    from dexmart_hmi import search

    def probe(a, base):
        if a.uart and a.backend == "mock-uart":
            return search.Found(a, (), 9, candidate=True)
        return []

    monkeypatch.setattr(hmi_app, "probe_attempt", probe)


def test_a_lone_candidate_is_shown_in_the_chooser_and_not_connected_by_itself(app, mock_search, monkeypatch):
    import dexmart_hmi.app as hmi_app

    _candidate_probe(monkeypatch, hmi_app)
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda title, text, **k: False)
    dialog, seen = _search_dialog(app, "mock-uart"), []
    _chooser_driver(dialog, hmi_app, seen, None)
    dialog._search_clicked()
    _until(app, lambda: seen and not dialog._searching, 60)
    _pump(app, 0.1)
    assert len(seen) == 1 and "站號 9" in seen[0]
    assert dialog.winfo_exists() and dialog.result is None and not dialog.connect_requested
    dialog.destroy()


def test_a_candidate_the_operator_picks_is_connected(app, mock_search, monkeypatch):
    import dexmart_hmi.app as hmi_app

    _candidate_probe(monkeypatch, hmi_app)
    dialog, seen = _search_dialog(app, "mock-uart"), []
    _chooser_driver(dialog, hmi_app, seen, 0)
    dialog._search_clicked()
    _until(app, lambda: dialog.result is not None, 60)
    assert dialog.result["backend"] == "mock-uart" and dialog.result["slave"] == 9


def test_a_lone_drive_waits_in_the_chooser_and_cancel_does_not_connect(app, mock_search, monkeypatch):
    import dexmart_hmi.app as hmi_app

    mock_search(bitrate=250_000)
    boxes = []
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda title, text, **k: boxes.append(text))
    monkeypatch.setattr("tkinter.messagebox.showinfo", lambda title, text, **k: boxes.append(text))
    dialog, seen = _search_dialog(app), []
    _chooser_driver(dialog, hmi_app, seen, None)
    dialog._search_clicked()
    _until(app, lambda: seen and not dialog._searching, 30)
    _pump(app, 0.1)
    assert not boxes and len(seen) == 1 and seen[0].endswith("Node 6")
    assert dialog.winfo_exists() and dialog.result is None and not dialog.connect_requested
    dialog.destroy()


def test_the_chooser_shows_the_whole_uart_line(app):
    from tkinter import font as tkfont

    import dexmart_hmi.app as hmi_app
    from dexmart_hmi import search

    channel = "/dev/serial/by-id/usb-1a86_USB_Single_Serial_5ACB042037-if00"
    label = f"{channel}  (/dev/ttyACM0  USB Single Serial)"
    found = search.Found(search.Attempt("uart", channel, label, 115200, "rtu"), (6,), 255)
    chooser = hmi_app.FoundChooser(app, [found])
    chooser.update_idletasks()
    line = chooser.listbox.get(0)
    assert all(text in line for text in ("115200", "255", "ID 6"))
    assert tkfont.Font(font=chooser.listbox["font"]).measure(line) <= chooser.listbox.winfo_reqwidth()
    chooser.destroy()


def test_enter_on_the_cancel_button_of_the_chooser_does_not_connect(app, mock_search):
    import dexmart_hmi.app as hmi_app

    mock_search(bitrate=250_000)
    dialog, pressed = _search_dialog(app), []
    dialog.master.deiconify()
    dialog.deiconify()

    def press():
        boxes = [w for w in dialog.winfo_children() if isinstance(w, hmi_app.FoundChooser)]
        if not boxes or not boxes[0].winfo_viewable():
            dialog.after(20, press)
            return
        boxes[0].cancel_button.focus_force()
        boxes[0].update()
        boxes[0].cancel_button.event_generate("<Return>")
        pressed.append(True)

    dialog.after(20, press)
    dialog._search_clicked()
    _until(app, lambda: pressed and not dialog._searching, 30)
    _pump(app, 0.2)
    assert dialog.result is None and not dialog.connect_requested
    dialog.destroy()


def test_enter_in_the_chooser_connects_the_first_row(app, mock_search):
    import dexmart_hmi.app as hmi_app

    mock_search(bitrate=250_000)
    dialog, selected = _search_dialog(app), []
    dialog.master.deiconify()
    dialog.deiconify()

    def press():
        boxes = [w for w in dialog.winfo_children() if isinstance(w, hmi_app.FoundChooser)]
        if not boxes or not boxes[0].winfo_viewable():
            dialog.after(20, press)
            return
        selected.extend(boxes[0].listbox.curselection())
        boxes[0].focus_force()
        boxes[0].update()
        boxes[0].event_generate("<Return>")

    dialog.after(20, press)
    dialog._search_clicked()
    _until(app, lambda: dialog.result is not None, 30)
    assert selected == [0]
    assert dialog.result["bitrate"] == 250_000 and dialog.connect_requested


def test_cancelling_a_chooser_of_candidates_goes_on_as_a_search_that_found_no_drive(
    app, mock_search, monkeypatch
):
    import dexmart_hmi.app as hmi_app

    _candidate_probe(monkeypatch, hmi_app)
    asked, seen = [], []
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda title, text, **k: asked.append(text) and False)
    dialog = _search_dialog(app, "mock-uart")
    _chooser_driver(dialog, hmi_app, seen, None)
    dialog._search_clicked()
    _until(app, lambda: asked, 60)
    assert asked[0].startswith("沒有通道找到驅動器。") and "已試：RTU／ASCII" in asked[0]
    assert "站號 33～254 還沒有搜尋" in asked[0]
    assert dialog.result is None and not dialog.connect_requested
    dialog.destroy()


def test_cancelling_a_chooser_that_held_a_drive_asks_nothing_more(app, mock_search, monkeypatch):
    import dexmart_hmi.app as hmi_app

    mock_search(bitrate=250_000)
    asked = []
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda title, text, **k: asked.append(text))
    monkeypatch.setattr("tkinter.messagebox.showinfo", lambda title, text, **k: asked.append(text))
    dialog, seen = _search_dialog(app), []
    _chooser_driver(dialog, hmi_app, seen, None)
    dialog._search_clicked()
    _until(app, lambda: seen and not dialog._searching, 30)
    _pump(app, 0.1)
    assert not asked
    dialog.destroy()


def _stopped_on_a_candidate(app, monkeypatch, hmi_app):
    from dexmart_hmi import search

    go, calls = threading.Event(), []

    def probe(a, base):
        calls.append(a)
        go.wait(10)
        return search.Found(a, (), 9, candidate=True) if a.uart else []

    attempts = tuple(
        search.Attempt("mock-uart", "mock", "mock", baud, search.RTU, slaves=(9,)) for baud in (9600, 19200)
    )
    monkeypatch.setattr(hmi_app, "probe_attempt", probe)
    monkeypatch.setattr(hmi_app.search, "plan", lambda *a, **k: search.Plan(attempts, ()))
    return go, calls


def test_stop_shows_the_candidates_seen_so_far_in_the_chooser(app, monkeypatch):
    import dexmart_hmi.app as hmi_app

    go, calls = _stopped_on_a_candidate(app, monkeypatch, hmi_app)
    dialog, seen = _search_dialog(app), []
    _chooser_driver(dialog, hmi_app, seen, 0)
    dialog._search_clicked()
    _until(app, lambda: calls)
    dialog._search_clicked()
    go.set()
    _until(app, lambda: seen and not dialog._searching, 30)
    _pump(app, 0.1)
    assert "站號 9" in seen[0] and dialog.vars["slave"].get() == "9"
    assert dialog.result is None and not dialog.connect_requested  # after 停止 the operator presses OK
    dialog.destroy()


def test_stop_then_cancelling_the_candidates_shows_stopped_and_asks_nothing(app, monkeypatch):
    import dexmart_hmi.app as hmi_app

    go, calls = _stopped_on_a_candidate(app, monkeypatch, hmi_app)
    asked = []
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda title, text, **k: asked.append(text))
    monkeypatch.setattr("tkinter.messagebox.showinfo", lambda title, text, **k: asked.append(text))
    dialog, seen = _search_dialog(app), []
    _chooser_driver(dialog, hmi_app, seen, None)
    dialog._search_clicked()
    _until(app, lambda: calls)
    dialog._search_clicked()
    go.set()
    _until(app, lambda: seen and not dialog._searching, 30)
    _pump(app, 0.1)
    assert not asked and dialog.note.cget("text") == "已停止"
    dialog.destroy()


def _refuse_on_error(monkeypatch, dialogs):
    """A refused OK fails the test: the real box would never return here, and the dialog would stay open."""
    errors = []

    def showerror(title, text, **k):
        errors.append(text)
        for dialog in dialogs:
            dialog.destroy()

    monkeypatch.setattr("tkinter.messagebox.showerror", showerror)
    return errors


def test_ok_ignores_a_blank_field_of_the_interface_not_in_use(app, monkeypatch):
    errors = _refuse_on_error(monkeypatch, [])
    dialog = _search_dialog(app, "mock-uart")
    dialog.vars["nodes"].set("")
    dialog._ok()
    assert not errors
    assert dialog.result and dialog.result["backend"] == "mock-uart" and "nodes" not in dialog.result

    dialog = _search_dialog(app, "mock")
    for key in ("baud", "slave"):
        dialog.vars[key].set("")
    dialog._ok()
    assert not errors
    assert dialog.result and dialog.result["backend"] == "mock"
    assert "baud" not in dialog.result and "slave" not in dialog.result


@pytest.mark.parametrize(
    "backend, key, bad",
    [("mock", "nodes", ""), ("mock", "nodes", "200"), ("mock-uart", "baud", ""), ("mock-uart", "slave", "0")],
)
def test_ok_refuses_a_bad_value_of_the_interface_in_use(app, monkeypatch, backend, key, bad):
    errors = []
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda title, text, **k: errors.append(text))
    dialog = _search_dialog(app, backend)
    dialog.vars[key].set(bad)
    dialog._ok()
    assert dialog.result is None and errors and dialog.winfo_exists()
    dialog.destroy()


def test_a_uart_find_connects_with_the_node_ids_field_blank(app, mock_search, monkeypatch):
    import dexmart_hmi.app as hmi_app

    mock_search(bitrate=None, baud=57600, protocol="rtu")
    real, seen, made = hmi_app.ConnectDialog, [], []
    errors = _refuse_on_error(monkeypatch, made)

    def dialog_that_searches(master, settings, failed=None):
        dialog = real(master, {**settings, "backend": "mock-uart"})
        made.append(dialog)
        dialog.vars["nodes"].set("")
        _chooser_driver(dialog, hmi_app, seen, 0)
        dialog.after(50, dialog._search_clicked)
        return dialog

    monkeypatch.setattr(hmi_app, "ConnectDialog", dialog_that_searches)
    app.edit_settings()
    assert not errors
    assert app.settings["backend"] == "mock-uart" and app.settings["nodes"]
    _until(app, lambda: app.motor is not None, 30)


def test_a_can_find_connects_with_the_baud_field_blank(app, mock_search, monkeypatch):
    import dexmart_hmi.app as hmi_app

    mock_search(bitrate=250_000)
    real, seen, made = hmi_app.ConnectDialog, [], []
    errors = _refuse_on_error(monkeypatch, made)
    baud = app.settings["baud"]

    def dialog_that_searches(master, settings, failed=None):
        dialog = real(master, settings)
        made.append(dialog)
        dialog.vars["baud"].set("")
        _chooser_driver(dialog, hmi_app, seen, 0)
        dialog.after(50, dialog._search_clicked)
        return dialog

    monkeypatch.setattr(hmi_app, "ConnectDialog", dialog_that_searches)
    app.edit_settings()
    assert not errors
    assert app.settings["bitrate"] == 250_000 and app.settings["baud"] == baud
    _until(app, lambda: app.motor is not None, 30)


def test_advanced_drive_model_is_the_driverlist_file_and_goes_to_the_current_axis(app, monkeypatch):
    from dexmart_hmi.app import AdvancedDialog

    warned = []
    monkeypatch.setattr("tkinter.messagebox.showwarning", lambda title, text, **k: warned.append(text))
    _connect(app)
    m, params = app.motor, app.pages["params"]
    _until(app, lambda: params.values.get("ram", {}).get("01-11") == 6, 10.0)
    dialog = AdvancedDialog(app, app)
    assert "OMS2MD1" in dialog.model_box.cget("values") and "PJI106" not in dialog.model_box.cget("values")
    assert app.access_level == 0  # as in A_HMI the model box is not held back by the access level
    monkeypatch.setattr(app.netio.page, "motion_on", lambda: True)
    dialog.model_box.set("OMS1MD1")
    dialog._model_picked()  # a Net IO run input is on: the pages would be bound again under it
    _pump(app, 0.3)
    assert "全部取消" in warned[-1] and m.forced_file is None and dialog.model_box.get() == "Auto"
    monkeypatch.setattr(app.netio.page, "motion_on", lambda: False)
    dialog.model_box.set("OMS1MD1")
    dialog._model_picked()  # A_HMI's notice, then its first version
    _until(app, lambda: m.forced_file == ("OMS1", "MD1", 100))
    _until(app, lambda: len(dialog.version_box.cget("values")) == 3)  # the boxes follow once it is applied
    assert "強制使用不同的說明顯示檔有風險" in warned[-1] and dialog.version_box.get() == "V0100"
    assert list(dialog.version_box.cget("values")) == ["V0100", "V0101", "V0102"]
    # as in A_HMI the chosen file counts as the drive's own: control stays allowed
    assert "指定參數檔 OMS1MD1 V0100" in app.conn_text.cget("text") and m.control_allowed
    dialog.version_box.set("V0102")
    dialog._version_picked()
    _until(app, lambda: m.forced_file == ("OMS1", "MD1", 102))
    _until(app, lambda: params.motor is m and params.tree.exists("01-11"))
    reopened = AdvancedDialog(app, app)  # the dialog shows what the axis uses
    assert (reopened.model_box.get(), reopened.version_box.get()) == ("OMS1MD1", "V0102")
    reopened.destroy()
    from dexmart_hmi.copy_params import motor_offset_ids, offset_ids

    monkeypatch.setitem(
        m.catalog, "01-23", m.catalog["01-11"]
    )  # a file whose 01-23 is not named a calibration
    assert "01-23" not in offset_ids(m.catalog) and "01-23" in motor_offset_ids(
        m
    )  # the firmware's file says so
    dialog.model_box.set("Auto")
    dialog._model_picked()
    _until(app, lambda: m.forced_file is None and m.control_allowed)
    _until(app, lambda: (dialog.model_box.get(), dialog.version_box.get()) == ("Auto", "V0100"))
    dialog.destroy()


def test_advanced_drive_model_shows_the_file_in_the_offline_view(app):
    from dexmart_hmi.app import AdvancedDialog

    app.access_level = 3
    params = app.pages["params"]
    dialog = AdvancedDialog(app, app)
    assert (dialog.model_box.get(), dialog.version_box.get()) == ("Auto", "V0000")
    dialog._use(("OMJ1", "MD1", 101))
    assert params.offline_box.get().startswith("OMJ1MD1 V0101") and dialog.version_box.get() == "V0101"
    dialog.destroy()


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
        lambda m=None, own=True: Holder.MIT if m is multi.controller.motors[6] else None,
    )
    drives[7].inject = "sdo_abort"  # a firmware without the object: logged, no box, no note
    multi.set_access_level(0)
    multi.send_access_level()
    _pump(multi, 1.0)
    assert drives[6].access_level == 3 and drives[7].access_level == 3  # 6 is under control, 7 refused
    assert "沒有寫入驅動器" not in multi.status_label.cget("text")
    monkeypatch.setattr(multi, "control_holder", lambda m=None, own=True: None)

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
    infos = []
    monkeypatch.setattr("tkinter.messagebox.showinfo", lambda *a, **k: infos.append(a))
    app.show_info()
    _until(app, lambda: infos)
    assert "Device name" in infos[0][1] and "1001h" not in infos[0][1]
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


# ---- review 2026-11-13 (whole project)
def _quiet(monkeypatch, window):
    for name in ("showerror", "showwarning", "showinfo"):
        monkeypatch.setattr(f"tkinter.messagebox.{name}", lambda *a, **k: None)
    monkeypatch.setattr(window, "confirm", lambda *a, **k: True)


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


def _net_io_writes(monkeypatch, m) -> list[int]:
    written: list[int] = []
    write = m._write_net_io

    def logged(x, *a, **kw):
        written.append(x)
        write(x, *a, **kw)

    monkeypatch.setattr(m, "_write_net_io", logged)
    return written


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


FWD, ALM_RST = 1, 8
X0 = 1 << 0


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
        if threading.current_thread().name == "hmi-estop":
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
        if threading.current_thread().name == "hmi-estop":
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
    import dexmart_hmi.pages as pages_mod

    _quiet(monkeypatch, multi)
    page, drive = _net_io(multi, {(9, 1): FWD}, x=0)
    m = page.motor
    events: list = []
    real, write = pages_mod._net_io_params, m._write_net_io
    monkeypatch.setattr(pages_mod, "_net_io_params", lambda mm: events.append("read") or real(mm))
    monkeypatch.setattr(m, "_write_net_io", lambda x, *a: events.append(x) or write(x, *a))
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


def _x_on(multi, monkeypatch, ram):
    _quiet(monkeypatch, multi)
    page, drive = _net_io(multi, ram, x=0)
    page.x_vars[0].set(True)
    page.write()
    _until(multi, lambda: drive.od[(0x3014, 0)] == 1 and not page._sending and page._drive_x == 1)
    return page, drive, page.motor


def _hold_the_stop_thread(monkeypatch, m) -> threading.Event:
    gate, logic = threading.Event(), m._net_io_logic

    def held():
        if threading.current_thread().name == "hmi-estop":
            gate.wait(3.0)
        return logic()

    monkeypatch.setattr(m, "_net_io_logic", held)
    return gate


def _mit_stop(multi, monkeypatch, m, stop):
    if stop == "single":
        multi.mit.page.disable()
        return
    group = multi.mit_group
    streamer = SimpleNamespace(error=OSError("link") if stop == "trip" else None, running=True, sent=1)
    streamer.stop = lambda: None
    monkeypatch.setattr(group.page, "group", {m.node: (m, streamer)})
    {"disable": group.page.disable, "close": group._close, "trip": group.page._tick}[stop]()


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

    def fc_lost():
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


def _hold(monkeypatch, m, name) -> tuple[threading.Event, threading.Event]:
    gate, reached, call = threading.Event(), threading.Event(), getattr(m, name)

    def held(*a, **k):
        reached.set()
        gate.wait(5.0)
        return call(*a, **k)

    monkeypatch.setattr(m, name, held)
    return gate, reached


def _mit_enable(multi, which, nodes=(6,)):
    if which == "single":
        multi.mit.page.enable()
        return
    multi.mit_group.show()
    for n in nodes:
        multi.mit_group.page.rows[n]["on"].set(True)
    multi.mit_group.page.enable()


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

    def lost():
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

    def lost(index, sub, value):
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

    def held(index, sub, value):
        if index == 0x303C + 9:
            entered.set()
            gate.wait(3.0)
        return write(index, sub, value)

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


def _start_a_stop_thread(multi) -> threading.Event:
    ends = threading.Event()
    stop = threading.Thread(target=lambda: ends.wait(5), daemon=True)
    stop.start()
    multi.stop_threads = (*multi.stop_threads, stop)
    return ends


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
    assert multi.control_holder(m) is None
    win.send_frame(_net_io_x_download(6, 2))
    assert "Net IO 控制中" in rec.errors.pop()
    assert drive.od[(0x3014, 0)] == 1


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
    assert multi.control_holder(m) is None
    win.send_frame(_net_io_x_download(6, 2))
    assert "Net IO 控制中" in rec.errors.pop()
    assert drive.od[(0x3014, 0)] == 1


def _hold_worker(multi) -> threading.Event:
    gate = threading.Event()
    multi.worker.submit(lambda: gate.wait(5.0))
    return gate


@pytest.mark.parametrize("script", [False, True])
def test_minimaster_x_after_a_queued_net_io_window_send_is_refused(multi, monkeypatch, tmp_path, script):
    """Reviewer 66e5827 (1): the Net IO window's send is queued, not run, when Mini-Master's next X goes."""
    rec = _recorder(multi, monkeypatch)
    page, drive = _net_io(multi, {(9, 1): FWD}, x=0, shown=False)
    multi.access_level = 3
    win = multi.minimaster
    if script:
        path = tmp_path / "netio.CL"
        path.write_text(f"CMD {_net_io_x_download(6, 1)}\nDELAY 500\nCMD {_net_io_x_download(6, 2)}\n")
        _run_list(win, path)
    else:
        win.send_frame(_net_io_x_download(6, 1))
    _until(multi, lambda: drive.od[(0x3014, 0)] == 1 and not win.in_flight)
    gate = _hold_worker(multi)
    page.x_vars[0].set(True)
    page.write()
    if script:
        _until(multi, lambda: rec.errors or win.in_flight, timeout=3.0)
    else:
        win.send_frame(_net_io_x_download(6, 2))
    gate.set()
    _until(
        multi,
        lambda: not win.in_flight and not multi.worker.busy() and win.list_state is not ListState.RUNNING,
    )
    _pump(multi, 0.3)
    assert drive.od[(0x3014, 0)] == 1
    assert any("Net IO 控制中" in e for e in rec.errors)


def test_minimaster_frame_after_a_queued_multidrive_send_is_refused(multi, monkeypatch):
    """Reviewer 66e5827 (2): the Multi-Drive job has not prepared or marked its nodes when Mini-Master sends."""
    _app, page, md_gate = _md_two_axes(multi, monkeypatch)
    md_gate.set()
    rec = _recorder(multi, monkeypatch)
    drive = multi.controller.transport.drives[6]
    drive.ram[(9, 1)] = FWD
    multi.access_level = 3
    win = multi.minimaster
    gate = _hold_worker(multi)
    try:
        page.send_commands()
        multi.md_window.withdraw()  # an open window refuses on its own; the queued send must refuse too
        win.send_frame(_net_io_x_download(6, 1))
        gate.set()
        _until(multi, lambda: not win.in_flight and not multi.worker.busy() and not page._busy)
        _pump(multi, 0.3)
        assert drive.od[(0x3014, 0)] == 0
        assert any("Multi-Drive 控制中" in e for e in rec.errors)
    finally:
        gate.set()
        page.stop_all()
        _until(multi, lambda: not multi.stopping() and not multi.worker.busy())


def test_minimaster_job_checks_the_other_windows_again_right_before_the_frame(multi, monkeypatch):
    """A window that took the node after the click and before the job ran: the job refuses on the worker."""
    rec = _recorder(multi, monkeypatch)
    _page, drive = _net_io(multi, {(9, 1): FWD}, x=0, shown=False)
    multi.access_level = 3
    win = multi.minimaster
    gate = _hold_worker(multi)
    try:
        win.send_frame(_net_io_x_download(6, 1))
        assert win.in_flight and not rec.errors
        multi.md_window.page.driven.add(6)
        gate.set()
        _until(multi, lambda: not win.in_flight)
    finally:
        gate.set()
        multi.md_window.page.driven.discard(6)
    assert drive.od[(0x3014, 0)] == 0
    assert any("Multi-Drive 控制中" in e for e in rec.errors)


def test_minimaster_x_after_a_net_io_window_send_and_before_its_refresh_is_refused(multi, monkeypatch):
    """Reviewer 581a80a (1): the Net IO send ended and its refresh read has not shown the drive's X yet."""
    rec = _recorder(multi, monkeypatch)
    page, drive = _net_io(multi, {(9, 1): FWD}, x=0, shown=False)
    multi.access_level = 3
    win = multi.minimaster
    page.x_vars[0].set(True)
    page.write()
    gate = _hold_worker(multi)
    try:
        _until(multi, lambda: drive.od[(0x3014, 0)] == 1 and not page._sending)
        assert not page.motion_on()
        win.send_frame(_net_io_x_download(6, 2))
        gate.set()
        time.sleep(0.5)
    finally:
        gate.set()
    _until(multi, lambda: not win.in_flight and not multi.worker.busy())
    assert drive.od[(0x3014, 0)] == 1
    assert any("Net IO 控制中" in e for e in rec.errors)


def _queued_minimaster_fc(multi, monkeypatch):
    rec = _recorder(multi, monkeypatch)
    multi.controller.transport.drives[6].ram[(1, 11)] = 6
    multi.access_level = 3
    return rec, multi.minimaster, multi.controller.transport.drives[6], multi.controller.motors[6]


def test_minimaster_own_queued_fc_does_not_hide_a_multidrive_send_queued_after_it(multi, monkeypatch):
    """Gemini 581a80a (2): Mini-Master's own pending MIT entry answered control_holder before Multi-Drive."""
    from dexmart import mit

    rec, win, drive, m = _queued_minimaster_fc(multi, monkeypatch)
    gate = _hold_worker(multi)
    try:
        win.send_frame("006#FFFFFFFFFFFFFFFC")
        assert win.in_flight and not rec.errors
        multi.md_window.page.queued.add(6)
        gate.set()
        _until(multi, lambda: not win.in_flight)
    finally:
        gate.set()
        multi.md_window.page.queued.discard(6)
    assert mit.ENTER_MOTOR_MODE not in drive.mit_frames and not m.mit_on
    assert any("Multi-Drive 控制中" in e for e in rec.errors)


def test_minimaster_checks_the_other_windows_again_after_prepare(multi, monkeypatch):
    """Gemini 581a80a (3): prepare() reads on the worker while Tk is free; a window takes the node meanwhile."""
    from dexmart import mit

    rec, win, drive, m = _queued_minimaster_fc(multi, monkeypatch)
    real = m.prepare

    def prepare():
        result = real()
        multi.md_window.page.driven.add(6)
        return result

    monkeypatch.setattr(m, "prepare", prepare)
    try:
        win.send_frame("006#FFFFFFFFFFFFFFFC")
        _until(multi, lambda: not win.in_flight)
    finally:
        multi.md_window.page.driven.discard(6)
    assert mit.ENTER_MOTOR_MODE not in drive.mit_frames and not m.mit_on
    assert any("Multi-Drive 控制中" in e for e in rec.errors)


def test_minimaster_job_refuses_cleanly_when_a_window_changes_under_its_check(multi, monkeypatch):
    """Gemini 581a80a (4): a Tk change while the worker reads the windows' state refuses with a reason."""
    from dexmart import mit

    rec, win, drive, m = _queued_minimaster_fc(multi, monkeypatch)
    real, tk_thread = multi.control_holder, threading.current_thread()

    def holder(*a, **k):
        if threading.current_thread() is not tk_thread:
            raise RuntimeError("Set changed size during iteration")
        return real(*a, **k)

    monkeypatch.setattr(multi, "control_holder", holder)
    win.send_frame("006#FFFFFFFFFFFFFFFC")
    _until(multi, lambda: not win.in_flight)
    assert mit.ENTER_MOTOR_MODE not in drive.mit_frames
    assert any("未送出" in e and "RuntimeError" not in e for e in rec.errors)


@pytest.mark.parametrize("window", ["multidrive", "multidrive_lite", "mit_group", "net_io"])
def test_minimaster_motion_is_refused_while_another_control_window_is_open(multi, monkeypatch, window):
    """Coarse rule (2026-12-01): no Mini-Master motion beside an open control window for that node."""
    rec = _recorder(multi, monkeypatch)
    drive = multi.controller.transport.drives[6]
    drive.ram[(9, 1)] = FWD
    multi.access_level = 3
    win = {
        "multidrive": multi.md_window,
        "multidrive_lite": multi.md_lite_window,
        "mit_group": multi.mit_group,
        "net_io": multi.netio,
    }[window]
    win.show()
    _pump(multi, 0.3)
    mm = multi.minimaster
    mm.send_frame(_net_io_x_download(6, 1))
    assert rec.errors and "視窗開著" in rec.errors[-1] and not mm.in_flight
    gate = _hold_worker(multi)
    try:
        win.withdraw()
        mm.send_frame(_net_io_x_download(6, 1))
        assert mm.in_flight
        win.deiconify()
        gate.set()
        _until(multi, lambda: not mm.in_flight)
    finally:
        gate.set()
        win.withdraw()
    assert drive.od[(0x3014, 0)] == 0 and "視窗開著" in rec.errors[-1]


@pytest.mark.parametrize("window", ["multidrive", "mit_group", "net_io"])
def test_a_control_window_does_not_open_while_minimaster_holds_a_node(multi, monkeypatch, window):
    rec = _recorder(multi, monkeypatch)
    drive = multi.controller.transport.drives[6]
    drive.ram[(9, 1)] = FWD
    multi.access_level = 3
    mm = multi.minimaster
    mm.send_frame(_net_io_x_download(6, 1))
    _until(multi, lambda: drive.od[(0x3014, 0)] == 1 and not mm.in_flight)
    win = {"multidrive": multi.md_window, "mit_group": multi.mit_group, "net_io": multi.netio}[window]
    win.show()
    _pump(multi, 0.2)
    assert win.state() == "withdrawn"
    assert any("Mini-Master" in w for w in rec.warnings + rec.errors)
    multi.emergency_stop()
    _until(multi, lambda: drive.od[(0x3014, 0)] == 0 and not multi.stopping())


def _other_path_controls_node_7(multi, monkeypatch, kind):
    rec = _recorder(multi, monkeypatch)
    multi.select_axis(7)
    drive7 = multi.controller.transport.drives[7]
    if kind == "cia402":
        _ready(rec)
        _enable(rec)
    elif kind == "net_io_window":
        multi.netio.show()
        _pump(multi, 0.5)
    else:
        drive7.ram[(9, 1)] = FWD
        multi.netio.show()
        _pump(multi, 0.5)
        page = multi.netio.page
        page.x_vars[0].set(True)
        page.write()
        _until(multi, lambda: drive7.od[(0x3014, 0)] == 1 and not page._sending)
        multi.netio.withdraw()
    return rec


@pytest.mark.parametrize("kind", ["cia402", "net_io_window", "net_io_x"])
def test_minimaster_motion_to_node_6_is_refused_while_another_path_controls_node_7(multi, monkeypatch, kind):
    rec = _other_path_controls_node_7(multi, monkeypatch, kind)
    drive6 = multi.controller.transport.drives[6]
    drive6.ram[(9, 1)] = FWD
    multi.access_level = 3
    mm = multi.minimaster
    asked = len(rec.asked)
    mm.send_frame(_net_io_x_download(6, 1))
    _pump(multi, 0.3)
    assert drive6.od[(0x3014, 0)] == 0 and not mm.in_flight and len(rec.asked) == asked
    assert rec.errors and ("Node 7" in rec.errors[-1] or "Net IO" in rec.errors[-1])


def _minimaster_holds_node_6(multi, monkeypatch):
    rec = _recorder(multi, monkeypatch)
    drive6 = multi.controller.transport.drives[6]
    drive6.ram[(9, 1)] = FWD
    multi.access_level = 3
    mm = multi.minimaster
    mm.send_frame(_net_io_x_download(6, 1))
    _until(multi, lambda: drive6.od[(0x3014, 0)] == 1 and not mm.in_flight)
    assert mm.holds(multi.controller.motors[6])
    return rec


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


def _md_jog_ready(app, monkeypatch):
    rec = _recorder(app, monkeypatch)
    _connect(app)
    app.access_level = 3
    drive, m = _drive(app), app.motor
    drive.ram[(1, 11)] = 2
    app.controller.nmt_start(6, confirm=True)
    md = m.multidrive()
    md.prepare()
    md.set_speed_limit(100)
    return rec, app.minimaster, drive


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


def _download_count(app, node):
    return sum(1 for f in app.controller.transport.sent if f.can_id == 0x600 + node and f.data[0] >> 5 == 1)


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

    def lost(index, sub, value):
        if (index, value) == (0x6040, 0):
            raise SdoTimeoutError("no reply")
        return real(index, sub, value)

    monkeypatch.setattr(m._sdo, "write_u16", lost)
    mm.send_frame("606#2B40600000000000")  # Disable Voltage
    _until(app, lambda: not mm.in_flight)
    assert c.enabled and mm.holds(m) and mm.drives()
    monkeypatch.setattr(m._sdo, "write_u16", real)
    app.emergency_stop()
    _until(app, lambda: not app.stopping() and not c.enabled)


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


def _stop_while_confirming(multi, rec, stop):
    def confirm(title, text, motor=None, **k):
        rec.asked.append(text)
        if stop == "esc":
            multi.stop_gen += 1
        elif stop == "net_io":
            multi.count_net_io_stops([multi.controller.motors[6]])
        elif stop == "disconnect":
            multi.disconnect()
        else:
            multi.md_window.page.driven.add(6)
        return True

    return confirm


@pytest.mark.parametrize("stop", ["esc", "net_io", "multidrive", "disconnect"])
@pytest.mark.parametrize("script", [False, True])
def test_minimaster_motion_is_not_sent_when_a_stop_or_another_window_came_during_its_confirm(
    multi, monkeypatch, tmp_path, stop, script
):
    rec = _recorder(multi, monkeypatch)
    _page, drive = _net_io(multi, {(9, 1): FWD}, x=0, shown=False)
    multi.access_level = 3
    win, m = multi.minimaster, multi.controller.motors[6]
    monkeypatch.setattr(multi, "confirm", _stop_while_confirming(multi, rec, stop))
    try:
        if script:
            path = tmp_path / "netio.CL"
            path.write_text(f"CMD {_net_io_x_download(6, 1)}\n")
            _run_list(win, path)
        else:
            win.send_frame(_net_io_x_download(6, 1))
        _until(multi, lambda: rec.errors and not win.in_flight)
        _pump(multi, 0.3)
    finally:
        multi.md_window.page.driven.discard(6)
    assert rec.asked and drive.od[(0x3014, 0)] == 0 and not m.net_io_on
    why = "Multi-Drive 控制中" if stop == "multidrive" else "已按停止"
    assert any(why in e for e in rec.errors)


def test_mit_group_axis_switch_and_closing_it_idle_are_not_stops(multi):
    gen = multi.stop_gen
    multi.mit_group.page.on_disconnected()
    multi.mit_group._close()
    assert multi.stop_gen == gen


def test_inf_in_an_interval_field_keeps_the_page_polling(app, monkeypatch):
    errors = []
    monkeypatch.setattr(app, "report_callback_exception", lambda *a: errors.append(a[1]))
    _connect(app)
    page = app.pages["params"]
    page.interval.set(float("inf"))
    page._tick()
    assert not errors and page._job is not None


def test_file_window_closed_during_a_compare(app, monkeypatch):
    from dexmart_hmi.pages import FileWindow

    errors = []
    monkeypatch.setattr(app, "report_callback_exception", lambda *a: errors.append(a[1]))
    monkeypatch.setattr("tkinter.messagebox.showinfo", lambda *a, **k: None)
    _connect(app)
    window = FileWindow(app, "x.json", {"eep": app.motor.read_all("eep")})
    window.compare()
    window.destroy()
    _until(app, lambda: not app.worker.busy())
    _pump(app, 0.5)
    assert not errors


def test_connection_dialog_ascii_sets_8n1(app):
    """The PJI drives speak ASCII as 8N1 (bench 2026-11-16); picking ASCII must not keep a 7-bit setting."""
    from dexmart_hmi.app import ConnectDialog

    dialog = ConnectDialog(
        app, {**app.settings, "bytesize": 7, "parity": "E", "stopbits": 2, "protocol": "rtu"}
    )
    dialog._protocol_changed("ascii")
    assert [dialog.vars[k].get() for k in ("protocol", "bytesize", "parity", "stopbits")] == [
        "ascii",
        "8",
        "N",
        "1",
    ]
    dialog._protocol_changed("rtu")
    dialog.vars["bytesize"].set("7")
    dialog._protocol_changed("rtu")  # RTU leaves the fields alone
    assert dialog.vars["bytesize"].get() == "7"
    dialog.destroy()


def test_link_changes_are_logged_once(app, monkeypatch):
    """Bench 2026-11-16: a pulled RS-485 cable and a drive power-off left nothing in the log."""
    from dexmart_hmi import app as hmi_app
    from dexmart_hmi.worker import FINE, LINK_ERROR, TIME_OUT

    seen = []
    monkeypatch.setattr(hmi_app.log, "info", lambda event, **kw: seen.append((event, kw)))
    for status, exc in (
        (FINE, None),
        (TIME_OUT, OSError("a")),
        (TIME_OUT, OSError("b")),
        (LINK_ERROR, OSError("c")),
        (FINE, None),
        (FINE, None),
    ):
        app._set_status(status, exc)
    assert [kw["state"] for e, kw in seen if e == "link"] == [TIME_OUT, LINK_ERROR, FINE]


def test_bus_off_shows_the_restart_command(app, monkeypatch):
    """A BUS-OFF interface stays off (restart-ms 0) and the HMI has no root: say what to run. ERROR-PASSIVE is
    what a powered-off motor gives and ends on its own: logged only."""
    from dexmart_hmi import app as hmi_app
    from dexmart_hmi.worker import FINE, TIME_OUT

    seen = []
    monkeypatch.setattr(hmi_app.log, "info", lambda event, **kw: seen.append(kw))
    _connect(app)
    state = ["ERROR-PASSIVE"]
    monkeypatch.setattr(app, "_can_state", lambda: state[0])
    monkeypatch.setitem(app.settings, "channel", "can1")
    app._set_status(TIME_OUT, OSError("a"))
    assert "ip link" not in app.status_label.cget("text") and seen[-1]["can_state"] == "ERROR-PASSIVE"
    app._set_status(FINE, None)
    state[0] = "BUS-OFF"
    app._set_status(TIME_OUT, OSError("a"))
    app._set_status(TIME_OUT, OSError("b"))  # the hint stays while the link is down
    assert "sudo ip link set can1 down && sudo ip link set can1 up" in app.status_label.cget("text")
    app._set_status(FINE, None)
    assert "ip link" not in app.status_label.cget("text")


def test_log_window_shows_the_newest_log(app, tmp_path, monkeypatch):
    from dexmart_hmi.app import LogWindow

    (tmp_path / "hmi-20261115.log").write_text("old\n", encoding="utf-8")
    (tmp_path / "hmi-20261116.log").write_text("".join(f"line {i}\n" for i in range(2500)), encoding="utf-8")
    opened = []
    monkeypatch.setattr("webbrowser.open", opened.append)
    w = LogWindow(app, tmp_path)
    text = w.text.get("1.0", "end")
    assert "line 2499" in text and "line 499\n" not in text and "old" not in text  # last LINES of the newest
    (tmp_path / "hmi-20261116.log").write_text("fresh\n", encoding="utf-8")
    w.refresh()
    assert w.text.get("1.0", "end").strip() == "fresh"
    w.open_folder()
    assert opened == [tmp_path.as_uri()]
    w.destroy()
    empty = LogWindow(app, tmp_path / "none")
    assert empty.text.get("1.0", "end").strip() == "沒有日誌"
    empty.destroy()


def _drag_log_scrollbar(w):
    ys = next(
        c
        for c in w.winfo_children()[0].winfo_children()
        if c.winfo_class() == "TScrollbar" and str(c.cget("orient")) == "vertical"
    )
    w.text.yview_moveto(0.5)
    w.update()
    top = w.text.yview()[0]
    first, last = ys.get()
    x, y = ys.winfo_width() // 2, int(ys.winfo_height() * (first + last) / 2)
    ys.event_generate("<ButtonPress-1>", x=x, y=y)
    for step in range(1, 6):
        ys.event_generate("<B1-Motion>", x=x, y=y + step * 10)
    ys.event_generate("<ButtonRelease-1>", x=x, y=y + 50)
    w.update()
    return w.text.yview()[0] - top


def test_the_log_does_not_open_while_a_modal_window_holds_the_grab(app, monkeypatch):
    """Under a grab the log would get no clicks (Chaim: the scrollbar did nothing): it names the window instead."""
    from dexmart_hmi.app import LogWindow

    notes = []
    monkeypatch.setattr(app, "note", lambda text, *a: notes.append(text))
    dialog = tkinter.Toplevel(app)
    dialog.title("連線設定")
    dialog.update()
    dialog.grab_set()
    app.open_log()
    app.update()
    assert not [w for w in app.winfo_children() if isinstance(w, LogWindow)]
    assert notes and "連線設定" in notes[-1]
    assert app.grab_current() == dialog
    dialog.destroy()


def test_the_log_opens_and_scrolls_when_no_grab_is_held(app, tmp_path, monkeypatch):
    from dexmart_hmi import log as hmi_log
    from dexmart_hmi.app import LogWindow

    (tmp_path / "hmi-20261116.log").write_text("".join(f"line {i}\n" for i in range(2000)), encoding="utf-8")
    monkeypatch.setattr(hmi_log, "log_dir", lambda: tmp_path)
    app.open_log()
    w = next(w for w in app.winfo_children() if isinstance(w, LogWindow))
    w.update()
    assert app.grab_current() is None  # the log never takes a grab: the stop button stays reachable
    assert _drag_log_scrollbar(w) > 0.05
    w.destroy()


def test_range_pick_clicks():
    from datetime import date

    from dexmart_hmi.daterange import RangePick

    d = lambda n: date(2026, 11, n)  # noqa: E731
    pick = RangePick(d(1), d(7))
    assert (pick.start, pick.end) == (d(1), d(7)) and pick.contains(d(4)) and not pick.contains(d(8))
    pick.click(d(20))
    assert (pick.start, pick.end) == (d(20), d(20))
    pick.click(d(25))
    assert (pick.start, pick.end) == (d(20), d(25)) and pick.text() == "2026-11-20 – 2026-11-25"
    pick.click(d(12))
    assert (pick.start, pick.end) == (d(12), d(12))
    pick.click(d(3))
    assert (pick.start, pick.end) == (d(3), d(12))
    pick.click(d(30))
    assert (pick.start, pick.end) == (d(30), d(30))
    pick.set(d(9), d(2))
    pick.click(d(15))
    assert (pick.start, pick.end) == (d(15), d(15))


def test_logged_days_reads_only_log_names(tmp_path):
    from datetime import date

    from dexmart_hmi.daterange import logged_days

    for name in ("hmi-20261115.log", "hmi-20261302.log", "hmi-x.log", "other-20261116.log"):
        (tmp_path / name).write_text("x\n", encoding="utf-8")
    assert logged_days(tmp_path) == {date(2026, 11, 15)}
    assert logged_days(tmp_path / "none") == set()


def test_log_export_dialog_exports_the_days_clicked_on_the_calendar(app, tmp_path, monkeypatch):
    from datetime import date, timedelta
    from tkinter import filedialog, messagebox

    from dexmart_hmi.app import LogExportDialog

    today = date.today()
    first = today.replace(day=1)
    days = [first + timedelta(days=n) for n in range(3)]
    logs = tmp_path / "logs"
    logs.mkdir()
    for day in days:
        (logs / day.strftime("hmi-%Y%m%d.log")).write_text(f"{day.isoformat()} a\n", encoding="utf-8")
    dest = tmp_path / "out.log"
    monkeypatch.setattr(filedialog, "asksaveasfilename", lambda **kw: str(dest))
    shown = []
    monkeypatch.setattr(messagebox, "showinfo", lambda *a, **kw: shown.append(a))
    monkeypatch.setattr(messagebox, "showerror", lambda *a, **kw: shown.append(a))
    monkeypatch.setattr("dexmart_hmi.app.log.session_start", None)
    dlg = LogExportDialog(app, logs)
    assert dlg.mode.get() == "range"
    dlg.calendar.show_month(first)
    dlg.calendar.buttons[days[1]].invoke()
    dlg.calendar.buttons[days[2]].invoke()
    assert dlg.range_text.cget("text") == f"{days[1].isoformat()} – {days[2].isoformat()}"
    dlg._export()
    assert dest.read_text(encoding="utf-8").splitlines() == [
        f"{days[1].isoformat()} a",
        f"{days[2].isoformat()} a",
    ]
    assert len(shown) == 1 and not dlg.winfo_exists()


def test_log_export_dialog_presets_and_month_buttons(app, tmp_path, monkeypatch):
    from datetime import date, timedelta

    from dexmart_hmi.app import LogExportDialog

    monkeypatch.setattr("dexmart_hmi.app.log.session_start", None)
    dlg = LogExportDialog(app, tmp_path)
    today = date.today()
    assert (dlg.pick.start, dlg.pick.end) == (today - timedelta(days=6), today)
    month = today.replace(day=1)
    assert today in dlg.calendar.buttons
    dlg.calendar._shift(-1)
    assert dlg.calendar.month == (month - timedelta(days=1)).replace(day=1)
    assert month not in dlg.calendar.buttons
    dlg.calendar._shift(1)
    dlg.calendar._shift(1)
    assert dlg.calendar.month.month == (month + timedelta(days=31)).month
    dlg._fill_preset(30)
    assert dlg.pick.start == today - timedelta(days=29) and dlg.calendar.month == month
    assert today in dlg.calendar.buttons
    dlg.destroy()


def test_access_level_keeps_the_parameter_texts_in_english(app):
    """User 2026-11-17: after level 3 in 進階設定 the parameter names were Chinese again."""
    _connect(app)
    app.set_language("en")
    _pump(app, 2.0)
    tree = app.pages["params"].tree
    names = lambda: [str(tree.item(i, "values")[2]) for i in tree.get_children() if not i.startswith("g")]  # noqa: E731
    assert all(n.isascii() for n in names())
    app.set_access_level(3)
    app.send_access_level()
    _pump(app, 3.0)
    tree = app.pages["params"].tree
    bad = [n for n in names() if not n.isascii()]
    assert not bad, bad[:5]


def test_offline_view_shows_the_file_of_the_last_connected_drive(app):
    """User 2026-11-17: without a connect at start-up the offline view showed the first file of the list (another
    drive family, Chinese only) instead of the drive's own."""
    page = app.pages["params"]
    assert not page.offline_box.get().startswith("OMS2MD1 V0100")
    _connect(app)
    app.disconnect()
    _until(app, lambda: app.controller is None)
    assert page.offline_box.get().startswith("OMS2MD1 V0100") and page.offline_catalog["02-01"].name
    app.set_language("en")  # the saved label ends in （內建）; the English list says (bundled)
    _until(app, lambda: app.pages["params"] is not page)  # the rebuild runs after the menu callback
    page = app.pages["params"]
    assert page.offline_box.get().startswith("OMS2MD1 V0100")
    assert not re.search("[\u4e00-\u9fff]", page.offline_catalog["02-01"].name)


def _group(multi, monkeypatch, nodes=(6, 7)):
    """The MIT multi-axis page with nodes ticked; confirm answers yes and records its text."""
    asked = []
    monkeypatch.setattr(multi, "confirm", lambda title, text, *a, **k: asked.append(text) or True)
    monkeypatch.setattr("tkinter.messagebox.showwarning", lambda *a, **k: asked.append(a))
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda *a, **k: asked.append(a))
    multi.mit_group.show()
    page = multi.mit_group.page
    assert set(page.rows) == {6, 7}  # node 8 is offline
    for n in nodes:
        page.rows[n]["on"].set(True)
    return page, asked


def _hmi_mit_threads():
    import threading

    return [t for t in threading.enumerate() if t.name == "hmi-mit" and t.is_alive()]


def test_mit_group_enables_and_disables_both_axes(multi, monkeypatch):
    page, asked = _group(multi, monkeypatch)
    drives = multi.controller.transport.drives
    page.enable()
    _until(multi, lambda: not page._enabling)
    assert len(asked) == 1 and "Node 6" in asked[0] and "Node 7" in asked[0]
    assert drives[6].enabled and drives[7].enabled
    assert all(s.running for _m, s in page.group.values()) and len(page.group) == 2
    _pump(multi, 0.5)  # the trip tick sees fresh feedback on both
    assert len(page.group) == 2
    assert multi.control_holder(multi.controller.motors[7]) is Holder.MIT  # held, not the current axis
    multi.select_axis(7)
    _pump(multi, 0.2)
    assert multi.motor.node == 6  # axis switch refused
    page.disable()
    _pump(multi, 0.3)
    assert not drives[6].enabled and not drives[7].enabled and not _hmi_mit_threads()


def test_mit_group_refuses_a_driver_change_on_another_axis_without_a_box(multi, monkeypatch):
    from dexmart_hmi.app import AdvancedDialog

    page, asked = _group(multi, monkeypatch, nodes=(7,))  # node 6, the current axis, stays free
    drives = multi.controller.transport.drives
    page.enable()
    _until(multi, lambda: not page._enabling)
    assert multi.control_holder(multi.motor) is None
    dialog = AdvancedDialog(multi, multi)
    try:
        assert dialog._busy("x", multi.motor)  # its rebind would send FD to node 7
    finally:
        dialog.destroy()
    assert len(asked) == 1  # the confirm only: a box while MIT streams hides the stop button
    _pump(multi, 0.3)
    assert drives[7].enabled and 7 in page.group
    page.disable()
    _pump(multi, 0.3)
    assert not drives[7].enabled


def test_mit_group_sends_nothing_when_one_prepare_is_refused(multi, monkeypatch):
    from dexmart.errors import SafetyError

    page, _asked = _group(multi, monkeypatch)
    m7 = multi.controller.motors[7]

    def refused():
        raise SafetyError("no")

    monkeypatch.setattr(m7, "prepare", refused)
    fcs = []
    for m in multi.controller.motors.values():
        monkeypatch.setattr(m, "enable", lambda m=m: fcs.append(m.node))
    drives = multi.controller.transport.drives
    page.enable()
    _until(multi, lambda: not page._job)
    _pump(multi, 0.2)
    assert fcs == [] and not page.group  # not one FC: every prepare() runs before the first FC
    assert not any(d.enabled for d in drives.values())


def test_mit_group_trips_both_axes_when_one_streamer_fails(multi, monkeypatch):
    page, asked = _group(multi, monkeypatch)
    drives = multi.controller.transport.drives
    page.enable()
    _until(multi, lambda: not page._enabling)
    assert drives[6].enabled and drives[7].enabled
    page.group[7][1].error = OSError("link")
    _until(multi, lambda: not page.group)
    _pump(multi, 0.3)
    assert not drives[6].enabled and not drives[7].enabled and not _hmi_mit_threads()
    assert any(isinstance(a, tuple) for a in asked)  # one warning box, from after(0)


def test_mit_group_is_stopped_by_the_emergency_stop(multi, monkeypatch):
    page, _asked = _group(multi, monkeypatch)
    drives = multi.controller.transport.drives
    page.enable()
    _until(multi, lambda: not page._enabling)
    multi.emergency_stop()
    _pump(multi, 0.3)
    assert not drives[6].enabled and not drives[7].enabled and not page.active() and not _hmi_mit_threads()


def test_mit_group_refuses_tau_above_the_drives_t_max_before_any_fc(multi, monkeypatch):
    from dexmart import mit

    page, asked = _group(multi, monkeypatch)
    drives = multi.controller.transport.drives

    def sent_beyond_fd():
        return [f for d in drives.values() for f in d.mit_frames if f != mit.EXIT_MOTOR_MODE]

    drives[7].ram[(7, 25)] = 20  # MIT_TMax 2.0 Nm
    page.rows[7]["tau"].set("3")
    page.enable()
    _until(multi, lambda: not page._enabling)
    _pump(multi, 0.3)
    assert not page.active() and sent_beyond_fd() == []
    assert any("T_MAX" in str(a) for a in asked[1:])
    asked.clear()
    page.enable()
    _pump(multi, 0.3)
    assert asked and not isinstance(asked[0], str) and "T_MAX" in str(asked[0])
    assert sent_beyond_fd() == []


def test_mit_group_emergency_stop_during_enable_disables_both(multi, monkeypatch):
    page, _asked = _group(multi, monkeypatch)
    import threading

    m7 = multi.controller.motors[7]
    real = m7.enable
    entered, stopped, sent = threading.Event(), threading.Event(), []

    def late_enable():
        entered.set()
        stopped.wait(5)
        real()
        sent.append(7)

    monkeypatch.setattr(m7, "enable", late_enable)
    drives = multi.controller.transport.drives
    page.enable()
    _until(multi, entered.is_set)  # the job is inside node 7's enable, past its cancelled() check
    multi.emergency_stop()
    stopped.set()  # node 7's FC goes out after the e-stop's FD
    assert page.active()  # the job is still running: no second Enable before its done
    _until(multi, lambda: not page._job)
    _pump(multi, 0.3)
    assert sent == [7]  # the race happened
    assert not drives[6].enabled and not drives[7].enabled and not _hmi_mit_threads()


def test_mit_group_axis_is_not_driven_by_the_single_window_and_its_disable_stops_all(multi, monkeypatch):
    page, _asked = _group(multi, monkeypatch)
    drives = multi.controller.transport.drives
    single = multi.mit.page
    single._enabled_gen, single._enabled_motor = multi.stop_gen, multi.motor  # a stale single-axis Enable
    page.enable()
    _until(multi, lambda: not page._job)
    assert drives[6].enabled and drives[7].enabled
    assert not single.can_send()  # the group holds node 6
    single.disable()
    _pump(multi, 0.3)
    assert not page.group and not drives[6].enabled and not drives[7].enabled and not _hmi_mit_threads()


def test_mit_group_disable_during_enable_leaves_the_window_usable(multi, monkeypatch):
    import threading

    page, _asked = _group(multi, monkeypatch)
    m7 = multi.controller.motors[7]
    real, go_on = m7.enable, threading.Event()

    def late_enable():
        go_on.wait(5)
        real()

    monkeypatch.setattr(m7, "enable", late_enable)
    drives = multi.controller.transport.drives
    page.enable()
    _until(multi, lambda: drives[6].enabled)
    page.disable()
    go_on.set()
    _until(multi, lambda: not page._job)
    _pump(multi, 0.3)
    assert not page.active() and not any(d.enabled for d in drives.values()) and not _hmi_mit_threads()


def test_mit_group_disable_while_a_stream_is_starting_sends_fd_at_once(multi, monkeypatch):
    page, _asked = _group(multi, monkeypatch)
    entered, proceed = _gate_mit_start(monkeypatch)
    drives = multi.controller.transport.drives
    for m in multi.controller.motors.values():
        m.set_watchdog(None)  # every FD counted below comes from the Disable, none from a watchdog
    try:
        page.enable()
        _until(multi, entered.is_set)  # node 6 got its FC; its streamer is inside Thread.start()
        streamers = [s for _m, s in page.group.values()]
        before = {n: _fd_count(d) for n, d in drives.items()}
        page.disable()
        assert all(_fd_count(d) > before[n] for n, d in drives.items())  # FD to both axes, from the Tk thread
        assert not any(d.enabled for d in drives.values())
    finally:
        proceed.set()
    _until(multi, lambda: not page._job)
    _pump(multi, 0.3)
    assert all(s.sent == 0 for s in streamers)
    assert not page.active() and not any(d.enabled for d in drives.values()) and not _hmi_mit_threads()


def test_mit_group_disable_sends_fd_even_when_a_stream_stop_fails(multi, monkeypatch):
    page, _asked = _group(multi, monkeypatch)
    drives = multi.controller.transport.drives
    page.enable()
    _until(multi, lambda: not page._enabling)
    assert drives[6].enabled and drives[7].enabled
    streamers = [s for _m, s in page.group.values()]
    real_stop = streamers[0].stop

    def broken():
        raise RuntimeError("stop failed")

    monkeypatch.setattr(streamers[0], "stop", broken)
    try:
        page.disable()
        assert not drives[6].enabled and not drives[7].enabled
        assert not streamers[1].running  # the stop that failed does not skip the next axis's stop
    finally:
        real_stop()  # end the thread the broken stop() left running


def test_mit_group_confirm_lists_each_node_and_decline_starts_nothing(multi, monkeypatch, tmp_path):
    page, asked = _group(multi, monkeypatch)
    drives = multi.controller.transport.drives
    monkeypatch.setattr(multi, "confirm", lambda title, text, *a, **k: asked.append(text) or False)
    page.enable()
    _pump(multi, 0.2)
    assert "Node 6　Kp" in asked[0] and "Node 7　Kp" in asked[0]
    assert not page.active() and not page.group and not any(d.enabled for d in drives.values())
    log_text = _log_text(tmp_path)
    assert "confirm what='Enable' node=7 answer=False" in log_text
    assert "confirm what='Enable' node=6 answer=False" in log_text
    monkeypatch.setattr(multi, "confirm", lambda title, text, *a, **k: asked.append(text) or True)
    page.enable()
    _until(multi, lambda: not page._enabling)
    assert drives[6].enabled and drives[7].enabled
    log_text = _log_text(tmp_path)
    assert "confirm what='Enable' node=7 answer=True" in log_text
    page.disable()
    _pump(multi, 0.3)
    assert not drives[6].enabled and not drives[7].enabled and not _hmi_mit_threads()


def test_mit_group_stale_feedback_on_one_axis_disables_both(multi, monkeypatch):
    page, _asked = _group(multi, monkeypatch)
    drives = multi.controller.transport.drives
    page.enable()
    _until(multi, lambda: not page._enabling)
    assert drives[6].enabled and drives[7].enabled
    real_mit = drives[7]._mit

    def silent(data):  # node 7 still acts on each MIT frame but answers none, so its feedback goes stale
        real_mit(data)
        return []

    monkeypatch.setattr(drives[7], "_mit", silent)
    _until(multi, lambda: not page.group)  # the tick trips on node 7's feedback age
    _pump(multi, 0.3)
    assert not drives[6].enabled and not drives[7].enabled and not _hmi_mit_threads()
    assert "Node 7" in page.note.cget("text")


def test_mit_group_earlier_axis_error_stops_the_job_before_the_next_fc(multi, monkeypatch):
    page, asked = _group(multi, monkeypatch)
    drives = multi.controller.transport.drives
    m6, m7 = multi.controller.motors[6], multi.controller.motors[7]
    fcs = []
    real_enable7, real_wait6 = m7.enable, m6.wait_state
    monkeypatch.setattr(m7, "enable", lambda: fcs.append(7) or real_enable7())

    def wait_then_fail(timeout, after_seq=0):  # node 6 errors after its FC, before node 7's FC is sent
        state = real_wait6(timeout, after_seq=after_seq)
        page.group[6][1].error = OSError("link")
        return state

    monkeypatch.setattr(m6, "wait_state", wait_then_fail)
    page.enable()
    _until(multi, lambda: not page._job)
    _pump(multi, 0.3)
    assert fcs == [] and not drives[6].enabled and not drives[7].enabled
    assert not page.group and not _hmi_mit_threads()
    assert any(isinstance(a, tuple) and "Node 6" in a[1] for a in asked)  # the Enable warning names node 6


def test_mit_group_dead_streamer_trips_the_group_while_the_next_axis_enables(multi, monkeypatch):
    page, _asked = _group(multi, monkeypatch)
    drives = multi.controller.transport.drives
    m6, m7 = multi.controller.motors[6], multi.controller.motors[7]
    real_enable7, entered, go_on = m7.enable, threading.Event(), threading.Event()

    def held_enable():  # node 7's FC waits while node 6 streams; longer than the trip check below
        entered.set()
        go_on.wait(10)
        real_enable7()

    def link_down(*_args, **_kwargs):
        raise OSError("link")

    monkeypatch.setattr(m7, "enable", held_enable)
    page.enable()
    _until(multi, entered.is_set)
    monkeypatch.setattr(m6, "send_mit", link_down)  # node 6's streamer dies with an error
    # the group trips within 3 s, while node 7's enable is still held (a job that finished would trip it later)
    _until(multi, lambda: not page.group, 3.0)
    assert not go_on.is_set()
    go_on.set()
    _until(multi, lambda: not page._job)
    _pump(multi, 0.3)
    assert not drives[6].enabled and not drives[7].enabled and not page.group and not _hmi_mit_threads()


def test_mit_group_refuses_an_axis_taken_while_the_confirm_is_open(multi, monkeypatch):
    page, asked = _group(multi, monkeypatch)
    drives = multi.controller.transport.drives
    m7 = multi.controller.motors[7]
    real_holder = multi.control_holder

    def confirm_then_take_node7(title, text, *a, **k):  # another window takes node 7 while the box is open
        asked.append(text)
        monkeypatch.setattr(
            multi,
            "control_holder",
            lambda m=None, own=True: Holder.MULTI_DRIVE if m is m7 else real_holder(m),
        )
        return True

    monkeypatch.setattr(multi, "confirm", confirm_then_take_node7)
    page.enable()
    _pump(multi, 0.3)
    assert not page.active() and not page.group and not any(d.enabled for d in drives.values())
    assert "Node 7" in page.note.cget("text") and "Multi-Drive" in page.note.cget("text")


def test_mit_group_esc_while_the_confirm_is_open_starts_nothing(multi, monkeypatch):
    page, asked = _group(multi, monkeypatch)
    drives = multi.controller.transport.drives

    def esc_then_yes(title, text, *a, **k):  # Esc is the emergency stop in dialogs too
        asked.append(text)
        multi.emergency_stop()
        return True

    monkeypatch.setattr(multi, "confirm", esc_then_yes)
    page.enable()
    _pump(multi, 0.5)
    assert not page.active() and not page.group and not any(d.enabled for d in drives.values())


def test_mit_group_bitrate_comes_from_the_live_connection(multi, monkeypatch):
    from dexmart_hmi import detect

    page = multi.mit_group.page
    calls = []
    monkeypatch.setattr(detect, "can_bitrate", lambda channel, run=None: calls.append(channel) or 250_000)
    multi.settings.update(
        bitrate=250_000, backend="socketcan", channel="7"
    )  # the dialog, edited after connect
    assert page._bitrate() == 1_000_000 and calls == []  # the mock connection's 1 Mbit counts
    assert page.bus_refusal(2000) == "" and page.bus_refusal(2001)  # 50 % of 1 Mbit: 2000 frames per second
    monkeypatch.delattr(multi, "connected_with")  # no connection record: the dialog's settings count again
    assert page._bitrate() == 250_000 and calls == ["can7"]


def test_mit_group_closing_the_window_disables_both_axes(multi, monkeypatch):
    page, _asked = _group(multi, monkeypatch)
    drives = multi.controller.transport.drives
    page.enable()
    _until(multi, lambda: not page._enabling)
    assert drives[6].enabled and drives[7].enabled
    multi.mit_group._close()
    _pump(multi, 0.3)
    assert not drives[6].enabled and not drives[7].enabled and not page.group and not _hmi_mit_threads()
    assert multi.mit_group.state() == "withdrawn"


def test_mit_group_disconnect_disables_both_axes(multi, monkeypatch):
    page, _asked = _group(multi, monkeypatch)
    drives = multi.controller.transport.drives
    page.enable()
    _until(multi, lambda: not page._enabling)
    assert drives[6].enabled and drives[7].enabled
    multi.disconnect()
    _until(multi, lambda: multi.controller is None)
    _pump(multi, 0.3)
    assert not drives[6].enabled and not drives[7].enabled and not page.group and not _hmi_mit_threads()


def _radio(page, n):
    from tkinter import ttk

    return next(
        w for w in page.table.winfo_children() if isinstance(w, ttk.Radiobutton) and w.cget("text") == str(n)
    )


def _entry(page, n, key):
    from dexmart_hmi.mit_group_window import KEYS

    row = sorted(page.rows).index(n) + 1
    return page.table.grid_slaves(row=row, column=3 + KEYS.index(key))[0]


def _target(page, n):
    return page.group[n][1]._target


def _press_enter(window, entry):
    entry.focus_force()
    window.update()
    entry.event_generate("<Return>")
    window.update()


def test_mit_group_radio_button_moves_the_sliders_to_that_axis(multi, monkeypatch):
    page, _asked = _group(multi, monkeypatch)
    assert page.selected.get() == 6 and "Node 6" in page.panel.cget("text")
    page.rows[6]["pos"].set("0.5")
    page.rows[7]["pos"].set("1.5")
    page.rows[7]["kp"].set("30")
    page.rows[7]["tau"].set("-1")
    assert page.scales["pos"].get() == pytest.approx(0.5)
    _radio(page, 7).invoke()
    assert page.selected.get() == 7
    assert "Node 7" in page.panel.cget("text")
    assert page.scales["pos"].get() == pytest.approx(1.5)
    assert page.scales["kp"].get() == pytest.approx(30)
    assert page.scales["tau"].get() == pytest.approx(-1)
    page._build_rows()  # the rows are rebuilt (a node came online): node 7 stays selected
    assert page.selected.get() == 7 and "Node 7" in page.panel.cget("text")


def test_mit_group_tau_slider_range_is_the_smaller_of_5_and_the_drives_t_max(multi, monkeypatch):
    page, _asked = _group(multi, monkeypatch)
    drives = multi.controller.transport.drives
    for n, t_max_raw, limit in ((6, 80, 5.0), (7, 20, 2.0)):  # 07-25 in 0.1 Nm
        drives[n].ram[(7, 25)] = t_max_raw
        multi.controller.motors[n].prepare()
        _radio(page, n).invoke()
        scale = page.scales["tau"]
        assert float(scale.cget("from")) == -limit and float(scale.cget("to")) == limit
        lo_label, hi_label = page._range_labels["tau"]
        assert lo_label.cget("text") == f"{-limit:g}" and hi_label.cget("text") == f"{limit:g}"
    assert float(page.scales["kp"].cget("to")) == 100.0


def test_mit_group_slider_dragged_to_an_end_stays_inside_the_slider_range(multi, monkeypatch):
    page, _asked = _group(multi, monkeypatch)
    multi.controller.transport.drives[7].ram[(7, 25)] = 21  # T_MAX 2.1 Nm
    multi.controller.motors[7].prepare()
    _radio(page, 7).invoke()
    for k, scale in page.scales.items():
        lo, hi = float(scale.cget("from")), float(scale.cget("to"))
        for end in (lo, hi):
            scale.tk.call(scale.cget("command"), str(end))
            assert lo <= float(page.rows[7][k].get()) <= hi, (k, end)


def test_mit_group_slider_drag_writes_the_field_and_pushes_only_that_axis(multi, monkeypatch):
    page, asked = _group(multi, monkeypatch)
    page.enable()
    _until(multi, lambda: not page._enabling)
    _radio(page, 7).invoke()
    before6 = _target(page, 6)
    page.scales["pos"].set(0.5004)  # a drag: the value snaps to the 0.001 step
    assert page.rows[7]["pos"].get() == "0.5"
    assert _target(page, 7)[0] == pytest.approx(0.5)
    assert _target(page, 6) == before6
    page.scales["kp"].set(12.4)
    assert page.rows[7]["kp"].get() == "12" and _target(page, 7)[2] == 12
    assert page.rows[6]["kp"].get() == "0" and _target(page, 6) == before6
    assert len(asked) == 1  # the confirm only: no box
    page.disable()
    _pump(multi, 0.3)


def test_mit_group_enter_in_a_field_refuses_or_applies_that_axis(multi, monkeypatch):
    page, asked = _group(multi, monkeypatch)
    page.enable()
    _until(multi, lambda: not page._enabling)
    before6, before7 = _target(page, 6), _target(page, 7)
    kp6 = _entry(page, 6, "kp")
    page.rows[6]["kp"].set("150")
    _press_enter(multi, kp6)
    assert "Node 6" in page.note.cget("text") and "150" in page.note.cget("text")
    assert _target(page, 6) == before6 and _target(page, 7) == before7
    assert len(asked) == 1
    page.rows[6]["kp"].set("5")
    _press_enter(multi, kp6)
    assert page.note.cget("text") == "" and _target(page, 6)[2] == 5
    assert _target(page, 7) == before7
    page.disable()
    _pump(multi, 0.3)


def test_mit_group_typing_moves_the_slider_but_sends_nothing_until_enter(multi, monkeypatch):
    page, _asked = _group(multi, monkeypatch)
    page.enable()
    _until(multi, lambda: not page._enabling)
    _radio(page, 7).invoke()
    before = _target(page, 7)
    page.rows[7]["kd"].set("2.5")
    assert page.scales["kd"].get() == pytest.approx(2.5)
    page.rows[7]["pos"].set("99")  # outside the scale: it sits at the end and the field is not rewritten
    assert page.scales["pos"].get() == pytest.approx(12.0) and page.rows[7]["pos"].get() == "99"
    page.rows[7]["kp"].set("abc")  # not a number: the scale stays where it was
    assert page.rows[7]["kp"].get() == "abc"
    _pump(multi, 0.2)
    assert _target(page, 7) == before
    page.rows[7]["pos"].set("0.25")
    page.rows[7]["kp"].set("3")
    _press_enter(multi, _entry(page, 7, "kd"))
    assert _target(page, 7) == (0.25, 0.0, 3.0, 2.5, before[4])
    page.disable()
    _pump(multi, 0.3)


def test_mit_group_slider_without_a_running_group_only_edits_the_field(multi, monkeypatch):
    page, asked = _group(multi, monkeypatch)
    page.scales["kp"].set(40)
    assert page.rows[6]["kp"].get() == "40" and not page.group and not asked
    _press_enter(multi, _entry(page, 6, "kp"))
    assert not page.group and not asked and page.note.cget("text") == ""


def test_mit_group_velocity_starts_at_zero_and_follows_the_row(multi, monkeypatch):
    page, asked = _group(multi, monkeypatch)
    scale = page.scales["vel"]
    assert float(scale.cget("from")) == -1.75 and float(scale.cget("to")) == 1.75
    page.rows[6]["vel"].set("0.5")
    page.enable()
    _until(multi, lambda: not page._enabling)
    assert _target(page, 6)[1] == 0.0 and _target(page, 7)[1] == 0.0
    assert page.rows[6]["vel"].get() == "0" and page.rows[7]["vel"].get() == "0"
    _radio(page, 7).invoke()
    before6 = _target(page, 6)
    scale.set(0.33)
    assert page.rows[7]["vel"].get() == "0.3" and _target(page, 7)[1] == pytest.approx(0.3)
    assert _target(page, 6) == before6
    page.rows[6]["vel"].set("-1.2")
    _press_enter(multi, _entry(page, 6, "vel"))
    assert _target(page, 6)[1] == pytest.approx(-1.2)
    page.rows[6]["vel"].set("2")
    _press_enter(multi, _entry(page, 6, "vel"))
    assert "Node 6" in page.note.cget("text") and "2" in page.note.cget("text")
    assert _target(page, 6)[1] == pytest.approx(-1.2)
    page.rows[6]["vel"].set("1")
    page.rows[7]["vel"].set("-0.5")
    page.send_targets()
    assert _target(page, 6)[1] == 1.0 and _target(page, 7)[1] == -0.5
    assert len(asked) == 1
    page.disable()
    _pump(multi, 0.3)


def test_mit_group_refuses_an_enable_with_a_velocity_out_of_range(multi, monkeypatch):
    page, asked = _group(multi, monkeypatch)
    page.rows[7]["vel"].set("-1.8")
    page.enable()
    _pump(multi, 0.3)
    assert not page.active() and not any(d.enabled for d in multi.controller.transport.drives.values())
    assert asked and not isinstance(asked[0], str) and "Node 7" in page.note.cget("text")


def test_mit_sliders_take_no_keyboard_focus(multi, monkeypatch):
    """Tab from a field must not land on a slider: End there jumps the target to the range end (12 rad)."""
    page, _asked = _group(multi, monkeypatch)
    single = [w for w in _all_widgets(multi.mit.page) if w.winfo_class() == "TScale"]
    assert single and all(not multi.getboolean(s.cget("takefocus")) for s in [*page.scales.values(), *single])
    assert _entry(page, 7, "tau").tk_focusNext() not in page.scales.values()


def test_mit_group_sliders_are_disabled_while_the_group_enables(multi, monkeypatch):
    page, _asked = _group(multi, monkeypatch)
    page.enable()
    assert all(s.instate(["disabled"]) for s in page.scales.values())  # a drag would not reach the stream
    _until(multi, lambda: not page._enabling)
    assert all(not s.instate(["disabled"]) for s in page.scales.values())
    page.disable()


def test_mit_bus_load_counts_the_running_streams(multi, monkeypatch):
    from types import SimpleNamespace

    page = multi.mit_group.page
    monkeypatch.setattr(page, "_bitrate", lambda: 250_000)  # 50 % = 500 MIT frames per second
    assert page.bus_refusal(500) == ""
    assert page.bus_refusal(501)
    single = multi.mit.page
    monkeypatch.setattr(single, "streamer", SimpleNamespace(rate_hz=300, running=True))
    assert page.bus_refusal(200) == "" and page.bus_refusal(201)  # the single stream's real rate counts
    monkeypatch.setattr(single, "_enabling", True)  # its Enable job: the stream starts after the FC
    single.streamer = SimpleNamespace(rate_hz=300, running=False)
    assert page.bus_refusal(201)
    single._enabling = False
    page.group = {7: (None, SimpleNamespace(rate_hz=400, stop=lambda: None))}
    try:
        assert page.bus_refusal(100) == "" and page.bus_refusal(101)  # the group's streams count
    finally:
        page.group = {}


def test_can_bitrate_reads_ip_link():
    from types import SimpleNamespace

    from dexmart_hmi import detect

    out = "3: can0: <NOARP,UP> mtu 16\n    can state ERROR-ACTIVE restart-ms 0\n\t  bitrate 500000 sample-point 0.875"
    assert detect.can_bitrate("can0", run=lambda *a, **k: SimpleNamespace(stdout=out)) == 500000
    assert detect.can_bitrate("vcan0", run=lambda *a, **k: SimpleNamespace(stdout="vcan")) is None


def test_stop_after_a_find_fills_the_form_and_leaves_the_dialog_open(app, monkeypatch):
    import dexmart_hmi.app as hmi_app

    go, calls = threading.Event(), []

    def probe(a, base):
        calls.append(a)
        go.wait(10)
        return [3] if a.backend == "mock" else []

    monkeypatch.setattr(hmi_app, "probe_attempt", probe)
    dialog, seen = _search_dialog(app), []
    _chooser_driver(dialog, hmi_app, seen, 0)
    dialog._search_clicked()
    _until(app, lambda: calls)
    dialog._search_clicked()
    go.set()
    _until(app, lambda: seen and not dialog._searching, 30)
    _pump(app, 0.1)
    assert dialog.winfo_exists() and dialog.result is None and not dialog.connect_requested
    assert dialog.vars["nodes"].get() == "3" and dialog.vars["backend"].get() == "mock"
    dialog.destroy()


def _tagged(params):
    return [p for p in params.tree.get_children() if "match" in params.tree.item(p, "tags")]


def _press_in_search(app, *keys):
    """Key events reach a widget only through the focus, and a withdrawn app has none: map it for the keys."""
    params = app.pages["params"]
    app.deiconify()
    try:
        app.notebook.select(params)
        app.update()
        params.search_entry.focus_force()
        app.update()
        for key in keys:
            params.search_entry.event_generate(key)
            app.update()
    finally:
        app.withdraw()


def test_params_search_shows_the_whole_row_it_jumps_to(app):
    params = app.pages["params"]
    app.deiconify()
    app.notebook.select(params)
    _pump(app, 0.3)
    rows = [p for p in params.tree.get_children() if p in params.offline_catalog]
    for pid in rows[len(rows) // 4 :: len(rows) // 4]:
        params.tree.yview_moveto(0)
        _pump(app, 0.05)
        params.search.set(pid)
        _pump(app, 0.2)
        _x, y, _w, height = params.tree.bbox(pid)
        full_height = params.tree.bbox(params.tree.get_children()[0], "#1") or (0, 0, 0, height)
        assert height == full_height[3] and y + height <= params.tree.winfo_height()


def test_params_search_tags_the_matches_and_selects_the_first(app):
    from dexmart_hmi.param_search import param_matches

    params = app.pages["params"]
    catalog = params.offline_catalog
    odd = next(p for p in params.tree.get_children() if "odd" in params.tree.item(p, "tags"))
    expected = param_matches(catalog, odd, app.locked_ids(catalog))
    assert odd in expected
    params.search.set(odd)
    _pump(app, 0.1)
    assert _tagged(params) == expected and all(p in catalog for p in expected)  # section rows never match
    assert {"odd", "match"} <= set(params.tree.item(odd, "tags"))  # the stripe stays under the highlight
    assert params.tree.selection() == (expected[0],)
    assert params.search_count.cget("text") == f"1／{len(expected)}"
    assert expected[0] in params.desc.cget("text")

    params.search.set("zzzz-no-such-parameter")
    _pump(app, 0.05)
    assert _tagged(params) == [] and params.search_count.cget("text") == "0"
    params.search.set("")
    _pump(app, 0.05)
    assert _tagged(params) == [] and params.search_count.cget("text") == ""


def test_params_search_after_the_rows_are_gone_points_at_nothing(app, monkeypatch):
    """Disconnect with no offline file to show: the table empties; the count and ▼ must not use deleted rows."""
    params = app.pages["params"]
    params.search.set("01-")
    _pump(app, 0.05)
    assert params.search_count.cget("text").startswith("1／")
    monkeypatch.setattr("dexmart_hmi.pages.offline_files", lambda: ({}, ""))
    params.on_disconnected()
    assert params.tree.get_children() == () and params.search_count.cget("text") == "0"
    params._step(1)


def test_params_search_next_and_previous_wrap(app):
    from dexmart_hmi.param_search import param_matches

    params = app.pages["params"]
    catalog = params.offline_catalog
    text = sorted(catalog)[0][:3]  # "01-": every parameter of the first group
    expected = param_matches(catalog, text, app.locked_ids(catalog))
    assert len(expected) >= 3
    params.search.set(text)
    _pump(app, 0.05)
    n = len(expected)
    assert params.tree.selection() == (expected[0],)
    params.search_prev.invoke()
    assert params.tree.selection() == (expected[-1],) and params.search_count.cget("text") == f"{n}／{n}"
    params.search_next.invoke()
    assert params.tree.selection() == (expected[0],) and params.search_count.cget("text") == f"1／{n}"
    _press_in_search(app, "<Return>")
    assert params.tree.selection() == (expected[1],)
    _press_in_search(app, "<Shift-Return>", "<Shift-Return>")
    assert params.tree.selection() == (expected[-1],)


def test_params_search_survives_a_refill_and_a_refresh_without_stealing_the_selection(app):
    from dexmart_hmi.param_search import param_matches

    _connect(app)
    params = app.pages["params"]
    catalog = params.motor.catalog
    text = sorted(catalog)[0][:3]
    expected = param_matches(catalog, text, app.locked_ids(catalog))
    params.search.set(text)
    _pump(app, 0.05)
    params.search_next.invoke()
    chosen = params.tree.selection()
    assert _tagged(params) == expected and chosen == (expected[1],)

    params._fill()  # rows rebuilt: tags and the selected match come back
    _pump(app, 0.05)
    assert _tagged(params) == expected and params.tree.selection() == chosen

    other = expected[2]
    params.tree.selection_set(other)
    _until(app, lambda: not params._pending)
    params.read_all()
    _until(app, lambda: not params._pending)
    _pump(app, 0.2)
    assert params.tree.selection() == (other,) and _tagged(params) == expected


def test_escape_in_the_search_box_still_runs_the_emergency_stop_and_then_clears(app, monkeypatch):
    _connect(app)
    params = app.pages["params"]
    params.search.set("01")
    _pump(app, 0.05)
    assert _tagged(params)
    order = []
    stop = app.emergency_stop
    monkeypatch.setattr(app, "emergency_stop", lambda: (order.append("stop"), stop()))
    params.search.trace_add("write", lambda *_: order.append("text=" + repr(params.search.get())))
    gen = app.stop_gen
    _press_in_search(app, "<Escape>")
    _until(app, lambda: params.search.get() == "")
    assert app.stop_gen == gen + 1
    assert order == ["stop", "text=''"]
    assert _tagged(params) == []


def test_header_shows_the_company_logo(app):
    from dexmart_hmi import theme

    assert app._logo is not None and app._logo.height() in (28, 56)
    for size in (28, 56):
        image = theme.tk.PhotoImage(
            master=app, file=str(theme.Path(theme.__file__).with_name("assets") / f"logo-{size}.png")
        )
        assert image.height() == size


def test_header_shows_the_logo_in_its_own_colours_on_white(app):
    header = app._logo_label.master
    assert header.cget("bg") == "#ffffff"
    for size in (28, 56):
        image = app.tk.call("image", "create", "photo", "-file", str(_logo_path(size)))
        dark = [
            (x, y)
            for x in range(0, app.tk.call("image", "width", image), 2)
            for y in range(0, size, 2)
            if not app.tk.call(image, "transparency", "get", x, y)
            and max(app.tk.call(image, "get", x, y)[:3]) < 80
        ]
        assert len(dark) > size, f"logo-{size}.png has no dark letters"


def _logo_path(size):
    from dexmart_hmi import theme

    return theme.Path(theme.__file__).with_name("assets") / f"logo-{size}.png"


def test_every_window_carries_the_company_icon(app):
    assert [image.height() for image in app._icons] == [32, 256]
    assert [image.width() for image in app._icons] == [32, 256]


def test_icon_ships_in_the_exe_and_the_deb():
    import struct
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    spec = (root / "packaging" / "dexmart_hmi.spec").read_text()
    assert '"assets/icon-32.png", "assets/icon-256.png"' in spec
    assert 'icon=os.path.join(SPECPATH, "windows", "DexmartHMI.ico")' in spec
    ico = (root / "packaging" / "windows" / "DexmartHMI.ico").read_bytes()
    reserved, kind, count = struct.unpack_from("<3H", ico)
    assert (reserved, kind) == (0, 1)
    sizes = [ico[6 + 16 * i] or 256 for i in range(count)]
    assert sizes == [16, 24, 32, 48, 64, 128, 256]
    deb = (root / "packaging" / "linux" / "build_deb.sh").read_text()
    assert "Icon=dexmart-hmi\n" in deb
    assert "usr/share/icons/hicolor/256x256/apps/dexmart-hmi.png" in deb


def test_logo_ships_in_the_package_and_the_frozen_build():
    import tomllib
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    data = tomllib.loads((root / "pyproject.toml").read_text())["tool"]["setuptools"]["package-data"]
    assert data["dexmart_hmi"] == ["assets/*.png"]
    spec = (root / "packaging" / "dexmart_hmi.spec").read_text()
    assert '"assets/logo-28.png", "assets/logo-56.png"' in spec
    assert '"data/driverlist/*.mdi2", "data/driverlist/*.ddi2"]' in spec


def _fd_sent(app):
    """FD frames sent so far, per node (MIT exit motor mode: FF x 7, FD)."""
    fd = b"\xff" * 7 + b"\xfd"
    counts: dict[int, int] = {}
    for frame in app.controller.transport.sent:
        if frame.data == fd:
            counts[frame.can_id] = counts.get(frame.can_id, 0) + 1
    return counts


def _keypads(app):
    from dexmart_hmi.pages import CalcDialog

    return [w for w in app.winfo_children() if isinstance(w, CalcDialog) and w.winfo_exists()]


def _double_click_param(app, pid):
    params = app.pages["params"]
    params.tree.selection_set(pid)
    app.update()
    params._edit()  # what <Double-1> on the row calls
    app.update()


@pytest.mark.parametrize("which", ["single", "group"])
def test_params_double_click_while_mit_streams_refuses_in_the_status_bar(multi, monkeypatch, which):
    shown = []
    for box in ("showwarning", "showinfo", "showerror"):
        monkeypatch.setattr(f"tkinter.messagebox.{box}", lambda *a, **k: shown.append(a))
    monkeypatch.setattr(multi, "confirm", lambda *a, **k: True)
    if which == "single":
        multi.run(multi.motor.prepare)
        multi.mit.page.enable()
        _until(multi, lambda: multi.mit.page.active())
    else:
        page = multi.mit_group.page
        multi.mit_group.show()
        page.rows[7]["on"].set(True)  # another axis streams: the keypad on node 6 would still hide its stop
        page.enable()
        _until(multi, lambda: not page._enabling and multi.mit_group.active())
        assert multi.control_holder(multi.motor) is None
    assert multi.mit_active()
    for pid in ("09-17", "01-11"):
        _double_click_param(multi, pid)
        assert not _keypads(multi) and not shown
        assert "MIT" in multi.status_label.cget("text")
    multi.access_level = 0
    locked = next(p for p, e in multi.motor.catalog.items() if multi.locked(e))
    _double_click_param(multi, locked)  # the access-level box is modal too
    assert not _keypads(multi) and not shown
    multi.emergency_stop()


def _open_keypad(app, _tmp_path):
    _double_click_param(app, "09-17")
    [keypad] = _keypads(app)
    return keypad


def _modal_dialogs():
    from dexmart_hmi import app as hmi_app
    from dexmart_hmi.copy_params import CopyDialog

    return {
        "keypad": _open_keypad,
        "connect": lambda app, _t: hmi_app.ConnectDialog(app, app.settings),
        "advanced": lambda app, _t: hmi_app.AdvancedDialog(app, app),
        "timing": lambda app, _t: hmi_app.TimingDialog(app, app),
        "log-export": lambda app, tmp_path: hmi_app.LogExportDialog(app, tmp_path),
        "copy": lambda app, _t: CopyDialog(app),
    }


@pytest.mark.parametrize("which", ["keypad", "connect", "advanced", "timing", "log-export", "copy"])
def test_escape_in_a_modal_dialog_runs_the_emergency_stop(multi, tmp_path, which):
    """A Toplevel <Escape> binding without "break" (even one that destroys the dialog) still lets the app-wide
    bind_all emergency stop run (Tk 8.6.17). A guard, not a regression test: the code before the 2026-11-26 fix
    passes it too."""
    params = multi.pages["params"]
    dialog = None
    multi.deiconify()
    try:
        multi.notebook.select(params)
        multi.update()
        dialog = _modal_dialogs()[which](multi, tmp_path)
        multi.update()
        dialog.focus_force()
        multi.update()
        target = dialog.focus_get() or dialog
        assert target.winfo_toplevel() is dialog
        before, gen = _fd_sent(multi), multi.stop_gen
        target.event_generate("<Escape>")
        multi.update()
        after = _fd_sent(multi)
    finally:
        multi.withdraw()
        if dialog is not None and dialog.winfo_exists():
            dialog.destroy()  # a dialog left with its grab would break the next tests
    assert multi.stop_gen == gen + 1
    assert {n: after.get(n, 0) - before.get(n, 0) for n in multi.controller.motors} == {6: 1, 7: 1, 8: 1}


def test_escape_in_the_copy_exclusion_list_runs_the_emergency_stop(multi):
    dialog = None
    multi.deiconify()
    try:
        multi.update()
        dialog = _copy_dialog(multi)
        menu = dialog.menus[3]
        menu.button.focus_force()
        multi.update()
        menu.button.event_generate("<space>")
        multi.update()
        assert multi.focus_get() is menu.tree  # the key goes to the list, its own borderless window
        before, gen = _fd_sent(multi), multi.stop_gen
        menu.tree.event_generate("<Escape>")
        multi.update()
        after = _fd_sent(multi)
        assert menu.popup is None
    finally:
        multi.withdraw()
        if dialog is not None and dialog.winfo_exists():
            dialog.destroy()
    assert multi.stop_gen == gen + 1
    assert {n: after.get(n, 0) - before.get(n, 0) for n in multi.controller.motors} == {6: 1, 7: 1, 8: 1}


def test_a_file_window_row_write_queued_before_a_level_drop_is_not_sent(multi, monkeypatch):
    """A double click on 01-23 at level 3 queues write_raw behind a long job; the level drops to 0 before it
    runs. The rule is asked when the write takes the motor's lock."""
    from dexmart.snapshot import Snapshot
    from dexmart_hmi.pages import FileWindow

    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda *a, **k: True)
    boxes = []
    for kind in ("showwarning", "showinfo", "showerror"):
        monkeypatch.setattr(f"tkinter.messagebox.{kind}", lambda title, text, **k: boxes.append(text))
    drive = multi.controller.transport.drives[6]
    old = drive.eep[(1, 23)]
    multi.set_access_level(3)
    window = FileWindow(multi, "other.json", {"eep": Snapshot("eep", {"01-23": old + 5})})
    release = threading.Event()
    try:
        multi.worker.submit(release.wait)
        window.tree.selection_set("01-23")
        window._write_one(None)
        assert multi.set_access_level(0) and multi.access_level == 0
    finally:
        release.set()
    _until(multi, lambda: not multi.worker.busy() and boxes, 30.0)
    assert drive.eep[(1, 23)] == old and "access level 3" in boxes[-1]
    window.destroy()


def test_a_keypad_write_queued_before_a_level_drop_is_not_sent(app, monkeypatch):
    from dexmart_hmi.pages import CalcDialog

    boxes = []
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda title, text, **k: boxes.append(text))
    _connect(app)
    drive = _drive(app)
    before = drive.ram.get((1, 23))
    app.set_access_level(3)
    keypad = CalcDialog(app, "01-23", {"eep": 0, "ram": 0})
    release = threading.Event()
    try:
        app.worker.submit(release.wait)
        keypad.target.set("ram")
        keypad.display.set("7")
        keypad._ok()
        assert app.set_access_level(0)
    finally:
        release.set()
    _until(app, lambda: not app.worker.busy() and boxes, 30.0)
    assert drive.ram.get((1, 23)) == before and "access level 3" in boxes[-1]


def test_a_failing_status_bar_does_not_keep_the_access_level_locked(multi, monkeypatch):
    """The worker reports the job to the status bar, then calls the job's callback. A Tk error in the status
    bar must not skip the callback: submit_write counts the write down there."""
    import tkinter

    def broken(*_a):
        raise tkinter.TclError("status bar gone")

    monkeypatch.setattr(multi, "report_callback_exception", lambda *a: None)
    monkeypatch.setattr(multi.worker, "_on_status", broken)
    ran = []
    multi.submit_write(lambda: 1, ran.append, ran.append)
    assert multi.param_writes == 1
    _until(multi, lambda: ran, 10.0)
    assert ran == [1] and multi.param_writes == 0 and multi.set_access_level(3)


@pytest.mark.parametrize(
    ("level", "by_hand", "copied"), [(0, True, False), (3, False, False), (3, True, True)]
)
def test_copy_writes_a_reserved_row_only_at_access_level_3_and_only_when_unticked_by_hand(
    app, copy_bus, level, by_hand, copied
):
    """06-27 is reserved and unnamed in OMS2MD1 V0100; the PJI106 holds 50 there, Max 99."""
    drives = copy_bus.connect("6-7")
    drives[6].eep[(6, 27)], drives[6].eep[(1, 4)] = 50, 3500
    drives[7].eep[(6, 27)], drives[7].max[(6, 27)] = 0, 99
    app.set_access_level(level)
    dialog = _copy_dialog(app)
    assert "06-27" in dialog.excluded
    if by_hand:
        io = dialog.menus[6]
        io.button.event_generate("<ButtonPress-1>")
        app.update()
        _press(io.tree, "06-27")
        dialog.close_menus()
    _press(dialog.targets, "7")
    _compare(app, dialog)
    _copy(app, dialog)
    assert drives[7].eep[(1, 4)] == 3500 and drives[7].eep[(6, 27)] == (50 if copied else 0)
    dialog.destroy()


def test_copy_writes_nothing_when_the_sources_file_changed_after_the_confirm(app, copy_bus):
    """The rows were chosen from the source's file; a file change queued ahead of the copy runs after the
    confirm: the copy then writes nothing and asks for a new comparison."""
    from dexmart_hmi.app import AdvancedDialog

    drives = copy_bus.connect("6-7")
    drives[6].eep[(1, 4)] = 3500
    dialog = _copy_dialog(app)
    _press(dialog.targets, "7")
    _compare(app, dialog)
    source = app.motor
    release = threading.Event()
    try:
        app.worker.submit(release.wait)
        advanced = AdvancedDialog(app, app)
        advanced._use(("OMS2", "MD1", 101))
        advanced.destroy()
        app.update()
        dialog.go_btn.invoke()
        assert dialog.busy and source.forced_file is None
    finally:
        release.set()
    _until(app, lambda: not dialog.busy, 60.0)
    assert source.forced_file == ("OMS2", "MD1", 101)
    assert drives[7].eep[(1, 4)] == 0 and "重新比較" in dialog.status.cget("text")
    dialog.destroy()


def test_file_write_shows_no_box_while_mit_streams(multi, monkeypatch):
    """A confirm or a result box would hide the MIT stop button: refused to the status bar, as the copy."""
    from dexmart.snapshot import Snapshot
    from dexmart_hmi.pages import FileWindow

    boxes = []
    for kind in ("askyesno", "showwarning", "showinfo", "showerror"):
        monkeypatch.setattr(f"tkinter.messagebox.{kind}", lambda title, text, **k: boxes.append(text) or True)
    drive = multi.controller.transport.drives[6]
    old = drive.eep[(1, 4)]
    window = FileWindow(multi, "other.json", {"eep": Snapshot("eep", {"01-04": old + 1})})
    streaming = [True]
    monkeypatch.setattr(multi, "mit_active", lambda: streaming[0])
    window.write_all()
    _pump(multi, 0.5)
    assert not boxes and drive.eep[(1, 4)] == old and "MIT" in multi.status_label.cget("text")
    streaming[0] = False
    window.write_all()
    streaming[0] = True  # MIT starts on another axis while the backup is read
    _until(multi, lambda: window.status.cget("text") == "未寫入", 30.0)
    assert not boxes and drive.eep[(1, 4)] == old
    window.destroy()


def test_file_compare_shows_no_box_when_mit_starts_during_the_read(multi, monkeypatch):
    """Compare was pressed with MIT idle; MIT enabled while the read ran: the result goes to the status bar."""
    from dexmart.snapshot import Snapshot
    from dexmart_hmi.pages import FileWindow

    boxes = []
    for kind in ("askyesno", "showwarning", "showinfo", "showerror"):
        monkeypatch.setattr(f"tkinter.messagebox.{kind}", lambda title, text, **k: boxes.append(text) or True)
    old = multi.controller.transport.drives[6].eep[(1, 4)]
    window = FileWindow(multi, "other.json", {"eep": Snapshot("eep", {"01-04": old + 1})})
    streaming = [False]
    monkeypatch.setattr(multi, "mit_active", lambda: streaming[0])
    window.compare()
    streaming[0] = True
    _until(multi, lambda: window.status.cget("text") == "完成", 30.0)
    assert not boxes and "處不一樣" in multi.status_label.cget("text")
    window.destroy()


def test_file_row_write_is_not_sent_after_an_emergency_stop_during_its_confirm(multi, monkeypatch):
    """Esc while the row's confirm box is open stops everything; answering yes afterwards must not write."""
    from dexmart.snapshot import Snapshot
    from dexmart_hmi.pages import FileWindow

    drive = multi.controller.transport.drives[6]
    old = drive.eep[(3, 5)]
    window = FileWindow(multi, "other.json", {"eep": Snapshot("eep", {"03-05": old + 1})})
    _pump(multi, 0.3)

    def confirm_after_estop(*_a, **_k):
        multi.stop_gen += 1
        return True

    monkeypatch.setattr("tkinter.messagebox.askyesno", confirm_after_estop)
    window.tree.selection_set("03-05")
    window._write_one(None)
    _pump(multi, 1.0)
    assert drive.eep[(3, 5)] == old
    window.destroy()


def _file_row_write(multi, monkeypatch, during_range_read=None):
    """A level-3 double-click on reserved 06-27 in a file window; during_range_read() runs when the write
    reads the drive's own Max of 06-27, after the confirm and before the download. Returns (drive, window)."""
    from dexmart.params import ParamId
    from dexmart.snapshot import Snapshot
    from dexmart_hmi.pages import FileWindow

    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda *a, **k: True)
    for kind in ("showwarning", "showinfo", "showerror"):
        monkeypatch.setattr(f"tkinter.messagebox.{kind}", lambda *a, **k: None)
    m = multi.motor
    drive = multi.controller.transport.drives[6]
    drive.max[(6, 27)] = 99
    multi.set_access_level(3)
    window = FileWindow(multi, "other.json", {"eep": Snapshot("eep", {"06-27": 51})})
    _pump(multi, 0.3)
    if during_range_read is not None:
        at = ParamId.parse("06-27").address("max")
        read_u16 = m._sdo.read_u16

        def read(index, sub):
            if (index, sub) == at:
                during_range_read()
            return read_u16(index, sub)

        monkeypatch.setattr(m._sdo, "read_u16", read)
    return drive, window


def _click_row(multi, window, pid):
    window.tree.selection_set(pid)
    window._write_one(None)
    _pump(multi, 1.0)


def test_file_row_write_is_not_sent_when_the_level_drops_during_its_range_read(multi, monkeypatch):
    drive, window = _file_row_write(multi, monkeypatch, lambda: setattr(multi, "access_level", 0))
    _click_row(multi, window, "06-27")
    assert drive.eep[(6, 27)] != 51
    window.destroy()


def test_file_row_write_is_not_sent_after_an_emergency_stop_during_its_range_read(multi, monkeypatch):
    def estop():
        multi.stop_gen += 1

    drive, window = _file_row_write(multi, monkeypatch, estop)
    _click_row(multi, window, "06-27")
    assert drive.eep[(6, 27)] != 51
    window.destroy()


def test_file_row_write_refuses_when_the_driver_file_changed_after_the_window_was_filled(multi, monkeypatch):
    """Filled under V0101, where 06-27 is named; switched to V0100, where it is reserved, before the click."""
    multi.motor.use_driver_file(("OMS2", "MD1", 101))
    drive, window = _file_row_write(multi, monkeypatch)
    assert window.tree.item("06-27", "values")[2] not in ("", "-")
    multi.motor.use_driver_file(("OMS2", "MD1", 100))
    mark = len(multi.controller.transport.sent)
    _click_row(multi, window, "06-27")
    assert drive.eep[(6, 27)] != 51 and not _downloads(multi, 6, mark)
    assert "驅動器型號已變更" in multi.status_label.cget("text")
    window.destroy()


def test_copy_compare_result_after_the_source_went_back_to_auto_does_not_crash(app, copy_bus, monkeypatch):
    """The source runs a hand-chosen file at level 0; Auto finds no file for its firmware, and the switch
    lands after the compare read and before Tk handles the result."""
    from dexmart_hmi import copy_params

    copy_bus.connect("6-7", firmware={6: "ZZZZMD1V999 x"})
    source = app.motor
    source.use_driver_file(("OMS2", "MD1", 100))
    app.driver_file_changed(source)
    _pump(app, 0.3)
    errors = []
    app.report_callback_exception = lambda *exc: errors.append(exc)
    dialog = _copy_dialog(app)
    _press(dialog.targets, "7")
    read = copy_params.read_comparison

    def read_then_auto(*a, **k):
        result = read(*a, **k)
        source.use_driver_file(None)
        return result

    monkeypatch.setattr(copy_params, "read_comparison", read_then_auto)
    _compare(app, dialog)
    _pump(app, 0.3)
    assert not errors
    assert not dialog.winfo_exists() or dialog.comparison is None
    if dialog.winfo_exists():
        dialog.destroy()


def test_copy_writes_no_row_when_the_targets_file_changes_during_its_backup_read(app, copy_bus, monkeypatch):
    """Level 3: 06-27 is named in OMS2MD1 V0101 and reserved in V0100. The switch lands after the window's
    target check, while copy_to reads the backup, before the first row goes out."""
    drives = copy_bus.connect("6-7", firmware={6: V101, 7: V101})
    drives[6].eep[(6, 27)] = 50
    drives[7].max[(6, 27)] = 99
    app.set_access_level(3)
    dialog = _copy_dialog(app)
    _press(dialog.targets, "7")
    _compare(app, dialog)
    assert _cells(dialog.table.right, "06-27") == ["0 → 50"]
    target = app.controller.motors[7]
    read_all = target.read_all

    def switch_then_read(where):
        target.use_driver_file(("OMS2", "MD1", 100))
        return read_all(where)

    monkeypatch.setattr(target, "read_all", switch_then_read)
    _copy(app, dialog)
    assert drives[7].eep[(6, 27)] == 0
    dialog.destroy()


def test_keypad_write_is_not_sent_after_an_emergency_stop_during_its_range_read(app, monkeypatch):
    """06-27 at level 3: the write reads the drive's own Min/Max before its download."""
    from dexmart.params import ParamId

    _connect(app)
    for kind in ("showwarning", "showinfo", "showerror"):
        monkeypatch.setattr(f"tkinter.messagebox.{kind}", lambda *a, **k: None)
    m, drive = app.motor, _drive(app)
    drive.max[(6, 27)] = 99
    app.set_access_level(3)
    app.pages["params"].edit("06-27")
    _pump(app, 0.5)
    (keypad,) = _keypads(app)
    at = ParamId.parse("06-27").address("max")
    read_u16 = m._sdo.read_u16

    def read(index, sub):
        if (index, sub) == at:
            app.stop_gen += 1
        return read_u16(index, sub)

    monkeypatch.setattr(m._sdo, "read_u16", read)
    keypad.target.set("ram")
    keypad.display.set("51")
    keypad._ok()
    _pump(app, 1.5)
    assert drive.ram[(6, 27)] != 51


def test_file_write_all_refuses_when_the_driver_file_changed_after_the_window_was_filled(
    multi, monkeypatch, tmp_path
):
    """Filled under V0100, where 06-27 is reserved and never written by 寫入驅動器; V0101 names it."""
    from dexmart_hmi import copy_params

    monkeypatch.setattr(copy_params, "backup_dir", lambda: tmp_path)
    drive, window = _file_row_write(multi, monkeypatch)
    multi.motor.use_driver_file(("OMS2", "MD1", 101))
    mark = len(multi.controller.transport.sent)
    window.write_all()
    _pump(multi, 1.5)
    assert drive.eep[(6, 27)] != 51 and not _downloads(multi, 6, mark)
    assert "驅動器型號已變更" in multi.status_label.cget("text")
    window.destroy()


def test_access_level_sends_to_no_further_node_after_an_emergency_stop(multi, monkeypatch):
    drives = multi.controller.transport.drives
    node6 = multi.controller.motors[6]
    write = node6.write_access_level

    def write_then_estop(level, stop=None):
        write(level, stop=stop)
        multi.stop_gen += 1

    monkeypatch.setattr(node6, "write_access_level", write_then_estop)
    multi.set_access_level(3)
    multi.send_access_level()
    _until(multi, lambda: drives[6].access_level == 3)
    _pump(multi, 1.0)
    assert drives[7].access_level != 3


def test_access_level_loop_passes_the_emergency_stop_check_to_the_motor(multi, monkeypatch):
    seen = []
    for m in multi.controller.motors.values():
        monkeypatch.setattr(m, "write_access_level", lambda level, stop=None: seen.append(stop))
    multi.set_access_level(3)
    multi.send_access_level()
    _until(multi, lambda: len(seen) >= 2)
    multi.stop_gen += 1
    assert all(s is not None and s() for s in seen)


def test_monitor_dynamic_reader_passes_the_emergency_stop_check(app):
    _connect(app)
    monitor = app.pages["monitor"]
    monitor._dynamic_ok = True
    monitor.kind.set("dynamic")
    seen = []
    app.motor.read_dynamic = lambda page=None, stop=None: seen.append(stop) or {}
    reader = monitor._reader()
    app.stop_gen += 1
    reader()
    assert seen and seen[0] is not None and seen[0]()


def test_dynamic_select_opens_no_box_while_mit_streams(app, monkeypatch):
    _connect(app)
    monitor = app.pages["monitor"]
    asked = []
    monkeypatch.setattr(app, "confirm", lambda *a, **k: asked.append(a) or True)
    monkeypatch.setattr(app, "mit_active", lambda: True)
    monitor.kind.set("dynamic")
    monitor._source_changed()
    assert not asked and monitor.kind.get() == "monitor" and not monitor._dynamic_ok
    assert "MIT" in app.status_label.cget("text")


def test_dynamic_is_not_read_while_its_confirm_box_is_open(app, monkeypatch):
    _connect(app)
    monitor = app.pages["monitor"]
    _until(app, lambda: not monitor._pending)
    read = []
    monkeypatch.setattr(app.motor, "read_dynamic", lambda page=None, stop=None: read.append(page) or {})

    def poll_while_the_box_is_open(*_a, **_k):
        monitor.refresh()
        _until(app, lambda: not monitor._pending)
        return False

    monkeypatch.setattr(app, "confirm", poll_while_the_box_is_open)
    monitor.kind.set("dynamic")
    monitor._source_changed()
    assert not read and monitor.kind.get() == "monitor"


def test_language_and_axis_refusals_open_no_box_while_mit_streams(multi, monkeypatch):
    from dexmart_hmi.i18n import lang

    boxes = []
    for kind in ("showwarning", "showinfo", "showerror"):
        monkeypatch.setattr(f"tkinter.messagebox.{kind}", lambda *a, **k: boxes.append(a))
    monkeypatch.setattr(multi, "mit_active", lambda: True)
    before = lang()
    multi.set_language("en")
    assert lang() == before and not boxes and "MIT" in multi.status_label.cget("text")
    multi.select_axis(7)
    assert multi.motor.node == 6 and not boxes


def test_save_file_shows_no_box_when_mit_starts_during_the_read(multi, tmp_path, monkeypatch):
    """參數另存為 was chosen with MIT idle; MIT enabled while the parameters were read: the result goes to the
    status bar."""
    from tkinter import filedialog

    boxes = []
    for kind in ("askyesno", "showwarning", "showinfo", "showerror"):
        monkeypatch.setattr(f"tkinter.messagebox.{kind}", lambda title, text, **k: boxes.append(text) or True)
    dest = tmp_path / "saved.json"
    monkeypatch.setattr(filedialog, "asksaveasfilename", lambda **kw: str(dest))
    streaming = [False]
    monkeypatch.setattr(multi, "mit_active", lambda: streaming[0])
    multi.pages["params"].save_file()
    streaming[0] = True
    _until(multi, lambda: boxes or str(dest) in multi.status_label.cget("text"), 30.0)
    assert not boxes and dest.exists()


def test_about_and_drive_info_show_no_box_while_mit_streams(multi, monkeypatch):
    """關於 chosen during MIT, and 驅動器資料 whose read ends after MIT started: both go to the status bar."""
    boxes = []
    monkeypatch.setattr("tkinter.messagebox.showinfo", lambda title, text, **k: boxes.append(title))
    streaming = [False]
    monkeypatch.setattr(multi, "mit_active", lambda: streaming[0])
    multi.show_info()
    streaming[0] = True
    _until(multi, lambda: boxes or "驅動器資料" in multi.status_label.cget("text"), 30.0)
    assert "驅動器資料 失敗" not in multi.status_label.cget("text")
    multi.show_about()
    assert boxes == []
    assert "關於" in multi.status_label.cget("text")


def test_menu_refusals_and_results_show_no_box_while_mit_streams(app, tmp_path, monkeypatch):
    """Access-level refusal, missing manual and a failed or saved diagnostics export, chosen during MIT."""
    from tkinter import filedialog

    import dexmart_hmi.app as app_module

    boxes = []
    for kind in ("askyesno", "showwarning", "showinfo", "showerror"):
        monkeypatch.setattr(
            f"tkinter.messagebox.{kind}", lambda title, text, **k: boxes.append(title) or True
        )
    monkeypatch.setattr(app, "mit_active", lambda: True)
    app.set_access_level(0)
    assert app.require_level("寫入") is False
    assert "需要存取等級 3" in app.status_label.cget("text")
    monkeypatch.setattr(app_module, "MANUAL_NAME", "no-such-manual.pdf")
    app.open_manual()
    assert "no-such-manual.pdf" in app.status_label.cget("text")
    dialogs = []
    monkeypatch.setattr(filedialog, "asksaveasfilename", lambda **kw: dialogs.append(kw) or "")
    monkeypatch.setattr(app_module, "ConnectDialog", lambda *a, **k: dialogs.append(a))
    app.export_diagnostics_dialog()
    assert "匯出診斷包" in app.status_label.cget("text")
    app.edit_settings()
    assert "連線設定" in app.status_label.cget("text")
    monkeypatch.setattr(app_module, "AdvancedDialog", lambda *a, **k: dialogs.append(a))
    monkeypatch.setattr(app_module, "TimingDialog", lambda *a, **k: dialogs.append(a))
    menubar = app.nametowidget(app["menu"])
    advanced = next(
        app.nametowidget(menubar.entrycget(i, "menu"))
        for i in range(menubar.index("end") + 1)
        if menubar.type(i) == "cascade" and menubar.entrycget(i, "label") == "進階"
    )
    for label in ("進階設定", "連線與更新"):
        advanced.invoke(label)
        assert label in app.status_label.cget("text")
    assert dialogs == [] and boxes == []


def test_app_boxes_without_a_parent_open_over_the_window_in_use(app, monkeypatch):
    """App.warn/error/info/ask leave the parent to theme.dialogs_follow_focus (bench 2026-11-12)."""
    import tkinter as tk

    from dexmart_hmi import theme

    tool = tk.Toplevel(app)
    try:
        parents = []
        monkeypatch.setattr(
            theme, "_show_dialog", lambda *a, **options: parents.append(options["parent"]) or "yes"
        )
        monkeypatch.setattr(app, "focus_get", lambda: tool)
        app.warn("t", "x")
        app.error("t", "x")
        app.info("t", "x")
        app.ask("t", "x")
        app.info("t", "x", parent=app)
        assert parents == [tool, tool, tool, tool, app]
    finally:
        tool.destroy()


def test_diagnostics_export_result_goes_to_the_status_bar_when_mit_starts_meanwhile(
    app, tmp_path, monkeypatch
):
    from tkinter import filedialog

    boxes = []
    for kind in ("showinfo", "showerror"):
        monkeypatch.setattr(f"tkinter.messagebox.{kind}", lambda title, text, **k: boxes.append(title))
    streaming = [False]
    monkeypatch.setattr(app, "mit_active", lambda: streaming[0])
    dest = tmp_path / "diag.zip"
    monkeypatch.setattr(
        filedialog, "asksaveasfilename", lambda **kw: streaming.__setitem__(0, True) or str(dest)
    )
    app.export_diagnostics_dialog()
    assert str(dest) in app.status_label.cget("text")
    streaming[0] = False

    def full(path):
        streaming[0] = True
        raise OSError("disk full")

    monkeypatch.setattr(filedialog, "asksaveasfilename", lambda **kw: str(dest))
    monkeypatch.setattr(app, "export_diagnostics", full)
    app.export_diagnostics_dialog()
    assert "disk full" in app.status_label.cget("text")
    assert boxes == []


def test_alarm_reset_and_reset_drive_are_refused_while_mit_streams(multi, monkeypatch):
    """Their confirm box would hide the stop button: refused on the status bar, nothing sent."""
    boxes, sent = [], []
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda title, text, **k: boxes.append(title) or True)
    monkeypatch.setattr(multi.motor, "alarm_reset", lambda **k: sent.append("alarm reset"))
    monkeypatch.setattr(multi.controller, "nmt_reset_node", lambda *a, **k: sent.append("reset node"))
    streaming = [True]
    monkeypatch.setattr(multi, "mit_active", lambda: streaming[0])
    multi.alarm_reset()
    assert "Alarm Reset" in multi.status_label.cget("text")
    multi.reset_node()
    assert "Reset Drive" in multi.status_label.cget("text")
    _pump(multi, 0.5)
    assert boxes == [] and sent == []
    streaming[0] = False
    multi.alarm_reset()
    multi.reset_node()
    _until(multi, lambda: len(sent) == 2)
    assert boxes == ["Alarm Reset", "Reset Drive"] and sent == ["alarm reset", "reset node"]


def _toolbar_tip(app, text):
    """The tooltip shown after the pointer rests on the right toolbar's button `text`, or None."""
    import tkinter as tk

    frames = [w for w in app.body.winfo_children() if isinstance(w, tk.Frame)]
    button = next(
        b for f in frames for b in f.winfo_children() if isinstance(b, tk.Button) and b.cget("text") == text
    )
    app.deiconify()
    _pump(app, 0.2)
    button.event_generate("<Enter>")
    _pump(app, 0.8)
    tips = [
        label.cget("text")
        for w in button.winfo_children()
        if isinstance(w, tk.Toplevel)
        for label in w.winfo_children()
    ]
    button.event_generate("<Leave>")
    _pump(app, 0.1)
    app.withdraw()
    assert not [w for w in button.winfo_children() if isinstance(w, tk.Toplevel)]
    return tips[0] if tips else None


def test_right_toolbar_buttons_name_their_function_on_hover(app):
    names = {
        "✔": "連線",
        "✖": "中斷連線",
        "MIT": "MIT 控制",
        "402": "CiA 402 控制",
        "IO": "Net IO",
        "╬": "多軸總覽",
        "⚙": "連線設定",
        "■": "緊急停止 (Esc)",
        "C": "Configure",
        "R": "Alarm Reset",
    }
    assert {text: _toolbar_tip(app, text) for text in names} == names
    app.set_language("en")
    _pump(app, 1.0)
    try:
        assert _toolbar_tip(app, "■") == "E-STOP (Esc)" and _toolbar_tip(app, "╬") == "All axes"
    finally:
        app.set_language("zh_TW")
        _pump(app, 1.0)


def test_parameter_write_tells_how_a_c_or_d_row_takes_effect(app, monkeypatch):
    """OMS2 V0100 05-23 is apply C, 01-02 apply D, 03-05 apply A (A_HMI NeedConfigNotice / NeedRePowerNotice)."""
    from dexmart_hmi.pages import CalcDialog

    _connect(app)
    drive, infos, errors = _drive(app), [], []
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda *a, **k: True)
    monkeypatch.setattr("tkinter.messagebox.showinfo", lambda title, text, **k: infos.append(text))
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda title, text, **k: errors.append(text))

    def write(pid, target):
        key = tuple(int(x) for x in pid.split("-"))
        infos.clear()
        app.status_label.configure(text="")
        d = CalcDialog(app, pid, {"eep": drive.eep[key], "ram": drive.ram[key]})
        d.target.set(target)
        d.display.set(str(drive.eep[key]))
        d._ok()
        _until(app, lambda: f"{pid} 已寫入" in app.status_label.cget("text"), 30.0)
        _pump(app, 0.3)
        return infos[:]

    assert [t for t in write("05-23", "ram") if "請按 C (Configure) 生效" in t and "05-23" in t]
    assert [t for t in write("05-23", "eep") if "請按 C (Configure) 生效" in t]
    assert [t for t in write("01-02", "eep") if "請重新上電後生效" in t and "01-02" in t]
    assert write("01-02", "ram") == []
    assert write("03-05", "eep") == []
    assert errors == []


def _drive_info(app, monkeypatch):
    infos = []
    monkeypatch.setattr("tkinter.messagebox.showinfo", lambda title, text, **k: infos.append(text))
    app.show_info()
    _until(app, lambda: infos, 30.0)
    return infos[0]


def test_drive_info_leaves_out_the_support_rows(app, monkeypatch):
    _connect(app)
    text = _drive_info(app, monkeypatch)
    assert "Device name (1008h)" in text and "Firmware (100Ah)" in text
    for row in ("型號：", "型號來源", "韌體已驗證", "可控制", "Error register", "Heartbeat"):
        assert row not in text


def test_hardware_version_shows_its_letter():
    from dexmart_hmi.app import hardware_label

    assert hardware_label("01") == "01（A 版）" and hardware_label("2") == "2（B 版）"
    assert hardware_label("26") == "26（Z 版）"
    assert [hardware_label(v) for v in ("0", "27", "UNKNOWN", "B", "")] == ["0", "27", "UNKNOWN", "B", ""]


def _drive_info_notes(app, monkeypatch):
    shown = []
    monkeypatch.setattr(
        "dexmart_hmi.pages.DriveInfoWindow", lambda app, motor, sections, page: shown.append(sections)
    )
    app.show_info()
    _until(app, lambda: shown, 30.0)
    return dict(shown[0])


def test_drive_info_at_level_0_reads_no_hweep(app, monkeypatch):
    _connect(app)
    reads = []
    monkeypatch.setattr(app.motor, "read_hw_info", lambda: reads.append(1))
    assert "HWEEP" not in _drive_info(app, monkeypatch) and reads == []


def test_drive_info_at_level_3_lists_the_hweep_rows_of_the_current_page(app, monkeypatch):
    _connect(app)
    app.access_level = 3
    drive = _drive(app)
    drive.hw_pages[0] = list(range(1000, 1032))
    sections = _drive_info_notes(app, monkeypatch)
    assert any("Device name (1008h)" in line for line in sections["驅動器"])
    rows = sections["HWEEP（第 0 頁）"]
    assert "HW03　BusV校正值1：1002　單位：0.01V" in rows
    assert not [r for r in rows if r.startswith("HW01")]  # "-" on page 0
    assert drive.ram[(9, 17)] == 0  # nothing selected a page


def test_drive_info_says_not_provided_when_the_drive_has_no_hweep(app, monkeypatch):
    errors = []
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda *a, **k: errors.append(a))
    _connect(app)
    app.access_level = 3
    _drive(app).hw_pages = None
    sections = _drive_info_notes(app, monkeypatch)
    assert sections["HWEEP"] == ["不提供 (3081h:03h 0x06020000)"] and errors == []


def test_drive_info_drops_the_hweep_rows_when_the_level_falls_during_the_read(app, monkeypatch):
    _connect(app)
    app.access_level = 3
    original = app.motor.read_hw_info
    lowered = threading.Event()

    def read_after_the_level_drops():
        assert lowered.wait(10)
        return original()

    monkeypatch.setattr(app.motor, "read_hw_info", read_after_the_level_drops)
    infos, shown = [], []
    monkeypatch.setattr("tkinter.messagebox.showinfo", lambda title, text, **k: infos.append(text))
    monkeypatch.setattr("dexmart_hmi.pages.DriveInfoWindow", lambda *a: shown.append(a))
    app.show_info()
    app.access_level = 0
    lowered.set()
    _until(app, lambda: infos, 30.0)
    assert shown == [] and "HWEEP" not in infos[0]


def test_an_open_drive_info_with_hweep_closes_when_the_level_drops(app):
    _connect(app)
    assert app.set_access_level(3)
    app.show_info()

    def windows():
        return [w for w in app.winfo_children() if type(w).__name__ == "DriveInfoWindow"]

    _until(app, windows, 30.0)
    first = windows()[0]
    app.show_info()  # a second 驅動器資料 replaces the first
    _until(app, lambda: windows() and windows()[0] is not first, 30.0)
    assert len(windows()) == 1
    assert app.set_access_level(0)
    app.update()
    assert windows() == []


def test_drive_info_opens_no_window_while_mit_streams(app, monkeypatch):
    _connect(app)
    app.access_level = 3
    shown, notes = [], []
    monkeypatch.setattr("dexmart_hmi.pages.DriveInfoWindow", lambda *a: shown.append(a))
    monkeypatch.setattr(app, "mit_active", lambda: True)
    monkeypatch.setattr(app, "note", lambda text, *a: notes.append(text))
    app.show_info()
    _until(app, lambda: [n for n in notes if "Device name" in n], 30.0)
    assert shown == [] and not [n for n in notes if "HWEEP" in n]


def test_drive_info_shows_the_hardware_letter(app, monkeypatch):
    _connect(app)
    assert "Hardware (1009h): 02（B 版）" in _drive_info(app, monkeypatch)


def test_drive_info_shows_the_serial_number_or_a_dash(app, monkeypatch):
    _connect(app)
    assert "SN (3082h): —" in _drive_info(app, monkeypatch)
    _drive(app).strings[0x3082] = "2036I04A0020"
    assert "SN (3082h): 2036I04A0020" in _drive_info(app, monkeypatch)


def _blinks(app) -> list[str]:
    """The C button's background over four blink ticks."""
    colours = []
    for _ in range(4):
        app._config_tick()
        colours.append(app.btn_config.cget("bg"))
    return colours


def _write_on_worker(app, m, pid, raw):
    done = []
    app.run(lambda: m.write_raw(pid, raw, "ram"), done.append, "test write")
    _until(app, lambda: done, 30.0)


def test_c_button_blinks_after_an_apply_c_write_until_configure(app, monkeypatch):
    from dexmart_hmi import theme

    asked = []
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda _t, text, **_k: asked.append(text) or True)
    _connect(app)
    assert _blinks(app) == [theme.ACCENT] * 4
    _write_on_worker(app, app.motor, "03-05", 200)
    assert _blinks(app) == [theme.ACCENT] * 4
    _write_on_worker(app, app.motor, "01-04", 4000)
    colours = _blinks(app)  # the 500 ms loop may have left either colour up: the phase is not fixed
    assert set(colours) == {theme.WARN, theme.ACCENT} and colours[0::2] == [colours[0]] * 2
    assert colours[1::2] == [colours[1]] * 2
    app.configure_drive()
    _until(app, lambda: not app.motor.config_pending, 30.0)
    assert asked and _drive(app).maintenance == [0x0027]
    assert _blinks(app) == [theme.ACCENT] * 4


def test_c_button_blinks_for_the_current_axis_only(multi):
    from dexmart_hmi import theme

    six = multi.motor
    assert six.node == 6
    _write_on_worker(multi, six, "01-04", 4000)
    multi.select_axis(7)
    assert _blinks(multi) == [theme.ACCENT] * 4
    multi.select_axis(6)
    assert theme.WARN in _blinks(multi)
    multi.disconnect()
    assert _blinks(multi) == [theme.ACCENT] * 4


def test_the_monitor_dynamic_page_select_does_not_blink_c(app):
    from dexmart_hmi import theme

    _connect(app)
    done = []
    app.run(lambda: app.motor.read_dynamic(2), done.append)
    _until(app, lambda: done, 30.0)
    assert _drive(app).ram[(9, 17)] == 2 and _blinks(app) == [theme.ACCENT] * 4


def _drive_info_window(app):
    assert app.set_access_level(3)
    app.show_info()

    def window():
        return next((w for w in app.winfo_children() if type(w).__name__ == "DriveInfoWindow"), None)

    _until(app, window, 30.0)
    return window()


def _text(window) -> str:
    return window.text.get("1.0", "end")


def test_drive_info_page_select_writes_09_17_asks_for_configure_and_reads_the_page(app, monkeypatch):
    asked = []
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda _t, text, **_k: asked.append(text) or True)
    _connect(app)
    drive = _drive(app)
    drive.hw_pages[2] = list(range(1000, 1032))
    window = _drive_info_window(app)
    assert tuple(window.page_box.cget("values")) == ("Page0", "Page1", "Page2", "Page3")  # .mdi2 09-17 Max
    assert window.page.get() == "Page0" and "HWEEP（第 0 頁）" in _text(window)
    window.page.set("Page2")
    window._page_picked()
    _until(app, lambda: drive.maintenance == [0x0027], 30.0)
    _until(app, lambda: "HWEEP（第 2 頁）" in _text(window), 30.0)
    assert drive.ram[(9, 17)] == 2 and "：1002" in _text(window)
    assert asked[0].startswith("Node 6") and "09-17" in asked[0]
    assert "Configure" in asked[1]
    assert not app.motor.config_pending
    assert app.pages["monitor"].page.get() == "Page2"  # A_HMI: one page index for Dynamic and HWInfor


def test_drive_info_page_select_without_configure_leaves_c_blinking(app, monkeypatch):
    from dexmart_hmi import theme

    answers = iter([True, False])
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda *_a, **_k: next(answers))
    _connect(app)
    window = _drive_info_window(app)
    window.page.set("Page1")
    window._page_picked()
    _until(app, lambda: "HWEEP（第 1 頁）" in _text(window), 30.0)
    _pump(app, 0.3)
    assert _drive(app).maintenance == [] and theme.WARN in _blinks(app)


def test_drive_info_page_above_the_file_max_is_refused(app, monkeypatch):
    errors = []
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda *_a, **_k: True)
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda _t, text, **_k: errors.append(text))
    _connect(app)
    window = _drive_info_window(app)
    window.page.set("Page4")
    window._page_picked()
    _until(app, lambda: errors, 30.0)
    assert "09-17" in errors[0] and "0..3" in errors[0]
    assert _drive(app).ram[(9, 17)] == 0 and window.page.get() == "Page0"
    assert _drive(app).maintenance == [] and not app.motor.config_pending


def test_drive_info_offers_no_page_change_when_the_drive_has_no_hweep(app):
    _connect(app)
    _drive(app).hw_pages = None
    window = _drive_info_window(app)
    assert "不提供" in _text(window) and str(window.page_box.cget("state")) == "disabled"


def test_drive_info_page_select_is_refused_while_mit_streams(app, monkeypatch):
    notes = []
    _connect(app)
    window = _drive_info_window(app)
    monkeypatch.setattr(app, "mit_active", lambda: True)
    monkeypatch.setattr(app, "note", lambda text, *a: notes.append(text))
    window.page.set("Page1")
    window._page_picked()
    _pump(app, 0.3)
    assert notes and _drive(app).ram[(9, 17)] == 0 and window.page.get() == "Page0"


def test_drive_info_writes_nothing_when_mit_started_during_the_page_confirm(app, monkeypatch):
    asked = []

    def answer(_t, text, **_k):
        asked.append(text)
        monkeypatch.setattr(app, "mit_active", lambda: True)  # an MIT group starts on another axis
        return True

    monkeypatch.setattr("tkinter.messagebox.askyesno", answer)
    _connect(app)
    window = _drive_info_window(app)
    window.page.set("Page1")
    window._page_picked()
    done = []
    app.run(lambda: None, done.append)
    _until(app, lambda: done, 30.0)
    _pump(app, 0.3)
    assert len(asked) == 1 and window.page.get() == "Page0"
    assert _drive(app).ram[(9, 17)] == 0 and _drive(app).maintenance == [] and not app.motor.config_pending


def test_drive_info_reads_no_hweep_again_while_mit_streams(app, monkeypatch):
    _connect(app)
    drive = _drive(app)
    window = _drive_info_window(app)
    drive.hw_pages[0] = list(range(2000, 2032))
    monkeypatch.setattr(app, "mit_active", lambda: True)
    window.reread(window.flow(app.stop_gen))
    done = []
    app.run(lambda: None, done.append)
    _until(app, lambda: done, 30.0)
    assert "：2002" not in _text(window)


def test_drive_info_page_change_writes_nothing_when_the_level_dropped_in_the_queue(app, monkeypatch):
    def answer(*_a, **_k):
        app.set_access_level(0)
        return True

    _connect(app)
    window = _drive_info_window(app)
    monkeypatch.setattr("tkinter.messagebox.askyesno", answer)
    window.page.set("Page1")
    window._page_picked()
    done = []
    app.run(lambda: None, done.append)
    _until(app, lambda: done, 30.0)
    assert _drive(app).ram[(9, 17)] == 0 and not app.motor.config_pending


def test_drive_info_configure_button_sends_configure_and_reads_the_rows_again(app, monkeypatch):
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda *_a, **_k: True)
    _connect(app)
    drive = _drive(app)
    window = _drive_info_window(app)
    drive.hw_pages[0] = list(range(2000, 2032))
    window.configure_button.invoke()
    _until(app, lambda: "HW03　BusV校正值1：2002" in _text(window), 30.0)
    assert drive.maintenance == [0x0027]


def test_drive_info_closes_on_axis_switch_and_disconnect(multi, monkeypatch):
    def windows():
        return [w for w in multi.winfo_children() if type(w).__name__ == "DriveInfoWindow"]

    _drive_info_window(multi)
    multi.select_axis(7)
    multi.update()
    assert windows() == []
    _drive_info_window(multi)
    multi.disconnect()
    multi.update()
    assert windows() == []


class _Ram(dict):
    """A mock drive's RAM that records every value written to 09-17."""

    def __init__(self, ram):
        super().__init__(ram)
        self.pages = []

    def __setitem__(self, key, value):
        if key == (9, 17):
            self.pages.append(value)
        super().__setitem__(key, value)


def _queue_page_change(app, window, page: str, between) -> None:
    """Pick `page` while the worker is busy, run `between` once the page job is queued, then let the worker go."""
    gate = threading.Event()
    app.worker.submit(gate.wait)
    window.page.set(page)
    window._page_picked()
    between()
    gate.set()
    done = []
    app.run(lambda: None, done.append)
    _until(app, lambda: done, 30.0)


def test_drive_info_page_change_writes_nothing_when_mit_starts_on_another_axis_in_the_queue(app, monkeypatch):
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda *_a, **_k: True)
    _connect(app)
    window = _drive_info_window(app)
    _queue_page_change(app, window, "Page1", lambda: setattr(app.mit_group.page, "_enabling", True))
    app.mit_group.page._enabling = False
    assert _drive(app).ram[(9, 17)] == 0 and not app.motor.config_pending


def test_drive_info_page_change_writes_nothing_when_the_axis_changed_in_the_queue(multi, monkeypatch):
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda *_a, **_k: True)
    six = multi.motor
    window = _drive_info_window(multi)
    _queue_page_change(multi, window, "Page1", lambda: multi.select_axis(7))
    assert multi.motor.node == 7
    assert multi.controller.transport.drives[6].ram[(9, 17)] == 0 and not six.config_pending


def test_drive_info_page_change_writes_nothing_after_an_axis_switch_and_back_in_the_queue(multi, monkeypatch):
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda *_a, **_k: True)
    six = multi.motor
    window = _drive_info_window(multi)

    def away_and_back():
        multi.select_axis(7)
        multi.select_axis(6)

    _queue_page_change(multi, window, "Page1", away_and_back)
    assert multi.motor is six
    assert multi.controller.transport.drives[6].ram[(9, 17)] == 0 and not six.config_pending


def test_drive_info_asks_no_configure_after_a_stop_during_the_page_read(app, monkeypatch):
    asked = []
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda _t, text, **_k: asked.append(text) or True)
    _connect(app)
    window = _drive_info_window(app)
    m = app.motor
    read = m.read_hw_info

    def read_then_stop():
        info = read()
        app.count_stop()
        return info

    monkeypatch.setattr(m, "read_hw_info", read_then_stop)
    window.page.set("Page1")
    window._page_picked()
    _until(app, lambda: "HWEEP（第 1 頁）" in _text(window), 30.0)
    _pump(app, 0.3)
    assert len(asked) == 1 and _drive(app).maintenance == []


def test_a_dynamic_poll_queued_behind_a_page_change_reads_the_new_page(app, monkeypatch):
    answers = iter([True, False])
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda *_a, **_k: next(answers))
    _connect(app)
    monitor = app.pages["monitor"]
    monitor._dynamic_ok = True
    monitor.kind.set("dynamic")
    monitor._source_changed()
    window = _drive_info_window(app)
    monitor.hold.set(True)
    _until(app, lambda: not monitor._pending, 30.0)
    drive = _drive(app)
    drive.ram = _Ram(drive.ram)
    _queue_page_change(app, window, "Page2", monitor.refresh)
    _until(app, lambda: not monitor._pending, 30.0)
    assert drive.ram.pages == [2] and monitor.page.get() == "Page2"


def test_drive_info_lists_every_page_up_to_the_09_17_max_named_or_not(app):
    from dataclasses import replace

    _connect(app)
    m = app.motor
    m._driver = replace(m.driver, hw_info={0: m.driver.hw_info[0]})
    window = _drive_info_window(app)
    assert tuple(window.page_box.cget("values")) == ("Page0", "Page1", "Page2", "Page3")


_READ_1001, _READ_6041 = "606#4001100000000000", "606#4041600000000000"


def _sent_like(app, text: str) -> int:
    from dexmart_hmi.minimaster import parse_cansend

    frame = parse_cansend(text)
    return sum(1 for f in app.controller.transport.sent if f == frame)


def _x_frames(app) -> list[Frame]:
    """Every SDO download of Net IO X (3014h) that went out to node 6."""
    return [
        f for f in app.controller.transport.sent if f.can_id == 0x606 and f.data[:4] == b"\x2b\x14\x30\x00"
    ]


def test_minimaster_opening_a_command_list_shows_its_lines_and_sends_nothing(app, monkeypatch, tmp_path):
    """No connection is needed to open one."""
    from dexmart_hmi import theme

    rec = _recorder(app, monkeypatch)
    win = app.minimaster
    assert win.list_state is ListState.EMPTY and win.start_button.instate(["disabled"])
    path = tmp_path / "list.CL"
    path.write_text(f"CMD {_READ_1001}\n\nDELAY 5\nCMD {_READ_6041}\n")
    win.load_list(path)
    shown = [win.listbox.get(i) for i in range(win.listbox.size())]
    assert len(shown) == 3 and f"CMD {_READ_1001}" in shown[0] and "DELAY 5" in shown[1] and "4" in shown[2]
    assert win.list_state is ListState.LOADED and win.at == 0
    assert win.listbox.itemcget(0, "background") == theme.MATCH_BG
    assert win.start_button.instate(["!disabled"]) and win.stop_button.instate(["disabled"])
    win.start_list()  # not connected: refused, nothing changes
    assert rec.warnings and win.list_state is ListState.LOADED
    _connect(app)
    before = _sent_like(app, _READ_1001)
    _pump(app, 0.2)
    assert _sent_like(app, _READ_1001) == before and win.list_state is ListState.LOADED
    bad = tmp_path / "bad.CL"
    bad.write_text("CMD 606#40\nWAIT 5\n")
    win.load_list(bad)
    assert (
        "2" in rec.errors.pop() and win.listbox.size() == 3
    )  # a file that does not parse keeps the old list


def test_minimaster_stop_keeps_the_position_and_start_resumes_after_the_last_sent_line(
    app, monkeypatch, tmp_path
):
    rec = _recorder(app, monkeypatch)
    _connect(app)
    win = app.minimaster
    path = tmp_path / "list.CL"
    path.write_text(f"CMD {_READ_1001}\nDELAY 400\nCMD {_READ_6041}\nDELAY 5\nCMD {_READ_1001}\n")
    win.load_list(path)
    reads = _sent_like(app, _READ_1001), _sent_like(app, _READ_6041)
    win.start_list()
    assert win.list_state is ListState.RUNNING and win.stop_button.instate(["!disabled"])
    assert win.start_button.instate(["disabled"]) and win.open_button.instate(["disabled"]) and win.busy()
    _until(app, lambda: win.at == 1)  # in the DELAY
    win.stop_list()
    assert win.list_state is ListState.PAUSED and win.at == 1 and not win.busy()
    assert win.start_button.instate(["!disabled"]) and win.stop_button.instate(["disabled"])
    assert win.listbox.itemcget(1, "background") != win.listbox.itemcget(0, "background")
    _pump(app, 0.6)  # the DELAY was cancelled: line 3 does not go out
    assert _sent_like(app, _READ_6041) == reads[1] and win.list_state is ListState.PAUSED
    win.start_list()
    _pump(app, 0.2)  # an interrupted DELAY waits its whole time again
    assert _sent_like(app, _READ_6041) == reads[1]
    _until(app, lambda: win.list_state is ListState.LOADED)  # the end resets to line 1
    assert _sent_like(app, _READ_6041) == reads[1] + 1 and _sent_like(app, _READ_1001) == reads[0] + 2
    assert win.at == 0 and not rec.errors and not rec.asked


def test_minimaster_stop_with_a_line_in_the_worker_does_not_send_it_and_resume_sends_it(
    multi, monkeypatch, tmp_path
):
    rec = _recorder(multi, monkeypatch)
    _page, drive = _net_io(multi, {(9, 1): FWD}, x=0, shown=False)
    multi.access_level = 3
    win, m = multi.minimaster, multi.controller.motors[6]
    path = tmp_path / "netio.CL"
    path.write_text(f"CMD {_net_io_x_download(6, 1)}\nDELAY 300\nCMD {_net_io_x_download(6, 0)}\n")
    win.load_list(path)
    gate = _hold_worker(multi)
    try:
        win.start_list()
        assert len(rec.asked) == 1 and win.in_flight
        win.stop_list()
        assert win.list_state is ListState.STOPPING and win.busy()
        assert win.start_button.instate(["disabled"]) and win.stop_button.instate(["disabled"])
    finally:
        gate.set()
    _until(multi, lambda: win.list_state is ListState.PAUSED)
    _pump(multi, 0.2)
    assert win.at == 0 and not rec.errors and not _x_frames(multi)  # no X and no stop frame either
    assert drive.od[(0x3014, 0)] == 0 and not m.net_io_on
    multi.count_net_io_stops([m])  # a Net IO stop while paused: resume takes fresh counts
    win.start_list()
    assert len(rec.asked) == 2  # asked again
    _until(multi, lambda: drive.od[(0x3014, 0)] == 1 and win.at == 1)
    multi.emergency_stop()
    _until(multi, lambda: not multi.stopping() and drive.od[(0x3014, 0)] == 0)
    assert win.list_state is ListState.LOADED and win.at == 0


def _block_once_after_the_call(monkeypatch, obj, name, when=lambda *a: True):
    hit, release = threading.Event(), threading.Event()
    real = getattr(obj, name)

    def blocking(*args, **kwargs):
        result = real(*args, **kwargs)
        if not hit.is_set() and when(*args):
            hit.set()
            release.wait(5.0)
        return result

    monkeypatch.setattr(obj, name, blocking)
    return hit, release


def _downloads_before_pausing_the_blocked_line(app, win, hit, release) -> int:
    _until(app, hit.is_set)
    before = _download_count(app, 6)
    win.stop_list()
    assert win.list_state is ListState.STOPPING
    release.set()
    _until(app, lambda: win.list_state is not ListState.STOPPING)
    _pump(app, 0.2)
    return before


def _minimaster_cia402(app, monkeypatch, frames):
    rec = _recorder(app, monkeypatch)
    drive = _ready(rec)
    app.cia402._close()
    app.access_level = 3
    win = app.minimaster
    for frame in frames:
        win.send_frame(frame)
        _until(app, lambda: not win.in_flight)
    assert not rec.errors
    return rec, drive, win, app.motor.cia402()


def test_minimaster_pause_during_the_mode_read_of_a_60ffh_line_sends_no_60ffh(app, monkeypatch, tmp_path):
    rec, drive, win, c = _minimaster_cia402(
        app, monkeypatch, ["606#2F60600003000000", "606#2B4060000F000000"]
    )
    assert c.state() == "operation_enabled"
    c.set_velocity_limit(1000)
    hit, release = _block_once_after_the_call(monkeypatch, c, "mode_display")
    path = tmp_path / "pv.CL"
    path.write_text("CMD 606#23FF600064000000\n")
    _run_list(win, path)
    before = _downloads_before_pausing_the_blocked_line(app, win, hit, release)
    assert _download_count(app, 6) == before and drive.od[(0x60FF, 0)] == 0
    assert win.list_state is ListState.PAUSED and win.at == 0 and not rec.errors
    app.emergency_stop()
    _until(app, lambda: not app.stopping())


@pytest.mark.parametrize("after", ["ready_to_switch_on", "switched_on"])
def test_minimaster_pause_during_the_enable_walk_sends_nothing_after_it(app, monkeypatch, tmp_path, after):
    from dexmart import cia402

    rec, drive, win, c = _minimaster_cia402(app, monkeypatch, ["606#2F60600003000000"])
    hit, release = _block_once_after_the_call(
        monkeypatch, c, "_wait_state", lambda wanted, _timeout: wanted == after
    )
    path = tmp_path / "enable.CL"
    path.write_text("CMD 606#2B4060000F000000\n")
    _run_list(win, path)
    before = _downloads_before_pausing_the_blocked_line(app, win, hit, release)
    assert _download_count(app, 6) == before and c.state() == after
    assert cia402.ENABLE_OPERATION not in drive.controlwords and not rec.errors
    assert win.list_state is ListState.PAUSED and win.at == 0
    app.emergency_stop()
    _until(app, lambda: not app.stopping())


@pytest.mark.parametrize("name, data2", [("JG", 50), ("CMA", 100)])
def test_minimaster_pause_inside_the_sdk_send_of_a_multidrive_line_sends_no_rpdo(
    app, monkeypatch, tmp_path, name, data2
):
    rec, win, drive = _md_jog_ready(app, monkeypatch)
    hit, release = _block_once_after_the_call(monkeypatch, app.motor.multidrive(), "_require_prepared")
    path = tmp_path / "md.CL"
    path.write_text(f"CMD {_multidrive_frame(6, name, data2)}\n")
    _run_list(win, path)
    _until(app, hit.is_set)
    win.stop_list()
    assert win.list_state is ListState.STOPPING
    release.set()
    _until(app, lambda: win.list_state is not ListState.STOPPING)
    _pump(app, 0.2)
    assert drive.rpdo_log == [] and not rec.errors
    assert win.list_state is ListState.PAUSED and win.at == 0


def test_minimaster_pause_during_the_log_write_of_an_fc_line_sends_no_fc(app, monkeypatch, tmp_path):
    from dexmart import mit
    from dexmart_hmi import log

    rec = _recorder(app, monkeypatch)
    _connect(app)
    app.access_level = 3
    win, drive = app.minimaster, _drive(app)
    hit, release = _block_once_after_the_call(
        monkeypatch, log, "info", lambda msg: msg == "Mini-Master motion"
    )
    path = tmp_path / "fc.CL"
    path.write_text("CMD 006#FFFFFFFFFFFFFFFC\n")
    _run_list(win, path)
    _until(app, hit.is_set)
    win.stop_list()
    release.set()
    _until(app, lambda: win.list_state is not ListState.STOPPING)
    _pump(app, 0.2)
    assert mit.ENTER_MOTOR_MODE not in drive.mit_frames and not app.motor.enable_attempted and not rec.errors
    assert win.list_state is ListState.PAUSED and win.at == 0


@pytest.mark.parametrize("how", ["esc", "disconnect", "reload", "close"])
def test_minimaster_esc_disconnect_reload_or_close_puts_the_list_back_to_line_one(
    app, monkeypatch, tmp_path, how
):
    _recorder(app, monkeypatch)
    _connect(app)
    win = app.minimaster
    path = tmp_path / "list.CL"
    path.write_text(f"CMD {_READ_1001}\nDELAY 300\nCMD {_READ_6041}\n")
    win.load_list(path)
    win.start_list()
    _until(app, lambda: win.at == 1)
    win.stop_list()
    before = _sent_like(app, _READ_6041)
    total = len(app.controller.transport.sent)
    if how == "esc":
        app.emergency_stop()
    elif how == "disconnect":
        app.disconnect()
    elif how == "reload":
        win.load_list(path)
    else:
        win._close()
    _pump(app, 0.5)
    if how == "close":
        sent = app.controller.transport.sent[total:]
        # the pages' own polls may read meanwhile; closing sends no stop and no write
        assert all(0x600 <= f.can_id < 0x680 and f.data[0] == 0x40 for f in sent), sent
    assert win.list_state is ListState.LOADED and win.at == 0 and win.listbox.size() == 3
    if how != "disconnect":
        assert _sent_like(app, _READ_6041) == before


@pytest.mark.parametrize("change", ["watchdog", "level", "window"])
def test_minimaster_resume_checks_the_list_again_and_asks_again(app, monkeypatch, tmp_path, change):
    """Resume after a pause: what changed meanwhile is checked again, and nothing goes out when it fails."""
    from dexmart import mit

    rec = _recorder(app, monkeypatch)
    _connect(app)
    app.access_level = 3
    win, drive = app.minimaster, _drive(app)
    command = "006#7FFF7FF000000800"
    path = tmp_path / "mit.CL"
    path.write_text(f"CMD 006#FFFFFFFFFFFFFFFC\nDELAY 30\nCMD {command}\nDELAY 300\nCMD {command}\n")
    win.load_list(path)
    win.start_list()
    assert len(rec.asked) == 1
    _until(app, lambda: win.at == 3)
    win.stop_list()
    _until(app, lambda: drive.mit_frames[-1] == mit.EXIT_MOTOR_MODE)  # the SDK watchdog
    sent = len(drive.mit_frames)
    if change == "watchdog":
        win.start_list()
        assert len(rec.asked) == 2 and "第 4 行" in rec.asked[-1]
        _until(app, lambda: win.list_state is ListState.PAUSED, 3.0)
        assert win.at == 4 and "第 5 行" in rec.errors.pop()
    elif change == "level":
        app.access_level = 0
        win.start_list()
        assert len(rec.asked) == 1 and "存取等級 3" in rec.errors.pop()
    else:
        monkeypatch.setattr(app.md_window, "shown", True)
        win.start_list()
        assert len(rec.asked) == 1 and "Multi-Drive" in rec.errors.pop()
    _pump(app, 0.4)
    assert len(drive.mit_frames) == sent and win.list_state is ListState.PAUSED
