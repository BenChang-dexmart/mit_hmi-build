"""HMI logic without hardware: status mapping, the python-can transport, and a window smoke test on mock."""

import threading
import time
from types import SimpleNamespace

import pytest

from dexmart import multidrive, sdo
from dexmart.errors import (
    ConfigError,
    SafetyError,
    SdoAbortError,
    SdoTimeoutError,
    TransportError,
)
from dexmart.frame import Frame
from dexmart.motor import NET_IO_X
from dexmart.pdo import default_cob_id
from dexmart_hmi import worker
from dexmart_hmi.minimaster import Holder, ListState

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

    def send_mit(*target, **kwargs):
        calls.append(target)
        if len(calls) == 3:
            raise ConfigError("refused")

    s = worker.MitStreamer(
        SimpleNamespace(send_mit=send_mit, stop_count=0, cancel_motion=lambda: None), rate_hz=500
    )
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
    s = worker.MitStreamer(
        SimpleNamespace(send_mit=lambda *a, **kw: calls.append(a), stop_count=0, cancel_motion=lambda: None),
        rate_hz=500,
    )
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
    # A fault intentionally left active can now raise an exit alert. Only the fixture's
    # implicit cleanup dismisses it. Tests calling _quit exercise the real dialog path.
    with monkeypatch.context() as cleanup:
        cleanup.setattr(theme, "_show_dialog", lambda *a, **k: "ok")
        try:
            window._quit()
            if window._quitting:  # retained disconnect still owns this Tk interpreter
                _until(window, lambda: not window._quitting)
        except BaseException:
            # A failed quit must not leave this Tk root alive under the next test's App.
            window.destroy()
            raise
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
    assert "創睿智能科技股份有限公司" in infos[0] and "創盟電子工業股份有限公司" in infos[0]
    assert all("Dexmart Robotics Inc." in text and "DEXMART TECHNOLOGY CORP." in text for text in infos)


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
    errors = []
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda _title, text, **k: errors.append(text))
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

    started, release = threading.Event(), threading.Event()
    cancelled = []

    def block_worker():
        started.set()
        release.wait(5)

    multi.worker.submit(block_worker)
    assert started.wait(1)
    multi.run(lambda: pytest.fail("cancelled job ran"), what="queued job", on_error=cancelled.append)

    try:
        with monkeypatch.context() as patch:
            patch.setattr(multi.controller.motors[6], "disable", broken)
            multi.emergency_stop()
        assert not drives[7].enabled
        assert errors and "Node 6" in errors[0]
        warning = "FD 送出失敗，請立即切斷馬達電源！"
        assert multi.status_label.cget("text") == warning
        _until(multi, lambda: cancelled)
        assert isinstance(cancelled[0], worker.JobCancelled)
        assert multi.status_label.cget("text") == warning
    finally:
        release.set()


@pytest.mark.parametrize("node, expected", [(6, "已送出停止（FD）"), (20, "沒有支援 FD 停止的節點。")])
def test_emergency_stop_status_reports_if_fd_was_sent(app, node, expected):
    app.settings["nodes"] = str(node)
    _connect(app)
    drive = _drive(app)
    before = _fd_count(drive)

    app.emergency_stop()

    assert app.status_label.cget("text") == expected
    assert _fd_count(drive) - before == int(app.motor.mit_capable)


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
        multi, "control_holder", lambda m=None: Holder.MIT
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
    """shown=False: the page read the drive, the window is closed again."""
    drive = multi.controller.transport.drives[6]
    for (g, i), v in (ram or {}).items():
        drive.ram[(g, i)] = v
    drive.od[(0x3014, 0)] = x
    multi.netio.show()
    _pump(multi, 1.0)
    if not shown:
        multi.netio.withdraw()
    return multi.netio.page, drive


def _capture_monitor_jobs(app, monkeypatch):
    jobs = []
    monkeypatch.setattr(app.worker, "submit", lambda fn, done=None, error=None, **kw: jobs.append(done))
    return jobs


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


def _enable_mode(rec, key):
    page = _page(rec.app)
    page.pick_mode(key)
    _enable(rec)
    assert not rec.errors and rec.app.motor.cia402().enabled


def _log_rows(path):
    import csv

    with path.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


# ---------------------------------------------------------------- log file, crash handler, diagnostics bundle


def _log_text(tmp_path):
    return "".join(
        p.read_text(encoding="utf-8") for p in (tmp_path / "dexmart_hmi" / "logs").glob("hmi-*.log")
    )


def _all_widgets(w):
    for c in w.winfo_children():
        yield c
        yield from _all_widgets(c)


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


def _diag_refresh(app, until):
    diag = app.pages["diag"]
    _until(app, lambda: not diag._pending)
    diag.refresh()
    _until(app, lambda: not diag._pending and until(diag.rows), 10.0)
    return diag


def _show_diag(app):
    app.deiconify()
    app.notebook.select(app.pages["diag"])
    diag = _diag_refresh(app, lambda rows: "Diag17" in rows)
    diag.tree.see("Diag17")
    app.update()
    diag.state_cells.sync()
    return diag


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


def _io_state_colours(diag):
    return {k: diag.state_cells.colours.get(k) for k in ("Diag16", "Diag17")}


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


def _block_diagnosis(monkeypatch):
    from dexmart.motor import Motor

    gate = threading.Event()
    real = Motor.read_diagnosis

    def slow(self):
        gate.wait(5)
        return real(self)

    monkeypatch.setattr(Motor, "read_diagnosis", slow)
    return gate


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


def _downloads(app, node, since):
    """The SDO downloads sent to a node after frame number `since`."""
    sent = app.controller.transport.sent
    return [f for f in sent[since:] if f.can_id == 0x600 + node and f.data[0] & 0xE0 == 0x20]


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


V101 = "OMS2MD1V101b 2026070210T11"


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


def _drive_of(app, node):
    return app.controller.transport.drives[node]


def _run_list(win, path) -> None:
    win.load_list(path)
    win.start_list()


def _multidrive_frame(node: int, name: str, data2: int = 0) -> str:
    body = bytes([multidrive.code(name)]) + (0).to_bytes(2, "little") + data2.to_bytes(2, "little")
    return f"{default_cob_id('rpdo', 1, node):03X}#{body.hex().upper()}"


def _net_io_x_download(node: int, x: int) -> str:
    return f"{0x600 + node:03X}#{sdo.download_u16_request(NET_IO_X, 0, x).hex().upper()}"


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


# ---- 2026-11-12 audit: the HMI in the hands of someone who does not know the code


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


def _failed_search_errors(monkeypatch):
    errors = []

    def show(title, text, parent=None, **k):
        errors.append(text)
        parent.after(10, parent.destroy)

    monkeypatch.setattr("tkinter.messagebox.showerror", show)
    return errors


def _cancel_the_chooser(monkeypatch, hmi_app):
    """The operator cancels the chooser. Returns the lines it listed."""
    seen = []

    def cancel(box):
        seen.extend(box.listbox.get(0, "end"))
        box.destroy()

    monkeypatch.setattr(hmi_app.FoundChooser, "choose", cancel)
    return seen


def _candidate_probe(monkeypatch, hmi_app):
    from dexmart_hmi import search

    def probe(a, base):
        if a.uart and a.backend == "mock-uart":
            return search.Found(a, (), 9, candidate=True)
        return []

    monkeypatch.setattr(hmi_app, "probe_attempt", probe)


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


def _refuse_on_error(monkeypatch, dialogs):
    """A refused OK fails the test: the real box would never return here, and the dialog would stay open."""
    errors = []

    def showerror(title, text, **k):
        errors.append(text)
        for dialog in dialogs:
            dialog.destroy()

    monkeypatch.setattr("tkinter.messagebox.showerror", showerror)
    return errors


# ---- review 2026-11-13 (whole project)
def _quiet(monkeypatch, window):
    for name in ("showerror", "showwarning", "showinfo"):
        monkeypatch.setattr(f"tkinter.messagebox.{name}", lambda *a, **k: None)
    monkeypatch.setattr(window, "confirm", lambda *a, **k: True)


def _net_io_writes(monkeypatch, m) -> list[int]:
    written: list[int] = []
    write = m._write_net_io

    def logged(x, *a, **kw):
        written.append(x)
        write(x, *a, **kw)

    monkeypatch.setattr(m, "_write_net_io", logged)
    return written


FWD, ALM_RST = 1, 8
X0 = 1 << 0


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
        if m._session.is_stopping(m.node):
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


def _start_a_stop_thread(multi) -> threading.Event:
    ends = threading.Event()
    stop = threading.Thread(target=lambda: ends.wait(5), daemon=True)
    stop.start()
    multi.stop_threads = (*multi.stop_threads, stop)
    return ends


def _hold_worker(multi) -> threading.Event:
    gate = threading.Event()
    multi.worker.submit(lambda: gate.wait(5.0))
    return gate


def _queued_minimaster_fc(multi, monkeypatch):
    rec = _recorder(multi, monkeypatch)
    multi.controller.transport.drives[6].ram[(1, 11)] = 6
    multi.access_level = 3
    return rec, multi.minimaster, multi.controller.transport.drives[6], multi.controller.motors[6]


def _minimaster_holds_node_6(multi, monkeypatch):
    """Mini-Master starts a run at access level 3; the level then drops to 0, where that run still keeps the
    other control paths out (at level 3 nothing does)."""
    rec = _recorder(multi, monkeypatch)
    drive6 = multi.controller.transport.drives[6]
    drive6.ram[(9, 1)] = FWD
    multi.access_level = 3
    mm = multi.minimaster
    mm.send_frame(_net_io_x_download(6, 1))
    _until(multi, lambda: drive6.od[(0x3014, 0)] == 1 and not mm.in_flight)
    assert mm.holds(multi.controller.motors[6])
    multi.access_level = 0
    return rec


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


def _download_count(app, node):
    return sum(1 for f in app.controller.transport.sent if f.can_id == 0x600 + node and f.data[0] >> 5 == 1)


def _stop_while_confirming(multi, rec, stop):
    def confirm(title, text, motor=None, **k):
        rec.asked.append(text)
        if stop == "esc":
            multi.stop_gen += 1
        elif stop == "net_io":
            multi.count_net_io_stops([multi.controller.motors[6]])
        else:
            multi.disconnect()
        return True

    return confirm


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


def _logo_path(size):
    from dexmart_hmi import theme

    return theme.Path(theme.__file__).with_name("assets") / f"logo-{size}.png"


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


def _file_row_write(multi, monkeypatch, at_the_last_checks=None):
    """A level-3 double-click on reserved 06-27 in a file window; at_the_last_checks() runs under the motor's
    lock, after the confirm and before the download. Returns (drive, window)."""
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
    if at_the_last_checks is not None:
        check_mask = m._check_mask

        def last_checks(*args):
            at_the_last_checks()
            return check_mask(*args)

        monkeypatch.setattr(m, "_check_mask", last_checks)
    return drive, window


def _click_row(multi, window, pid):
    window.tree.selection_set(pid)
    window._write_one(None)
    _pump(multi, 1.0)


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


def _drive_info(app):
    previous = app._hweep_window
    app.show_info()
    _until(app, lambda: app._hweep_window is not None and app._hweep_window is not previous, 30.0)
    return app._hweep_window.text.get("1.0", "end-1c")


def _drive_info_notes(app, monkeypatch):
    shown = []
    monkeypatch.setattr(
        "dexmart_hmi.pages.DriveInfoWindow", lambda app, motor, sections, page: shown.append(sections)
    )
    app.show_info()
    _until(app, lambda: shown, 30.0)
    return dict(shown[0])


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


def _drive_info_window(app):
    assert app.set_access_level(3)
    app.show_info()

    def window():
        return next((w for w in app.winfo_children() if type(w).__name__ == "DriveInfoWindow"), None)

    _until(app, window, 30.0)
    return window()


def _text(window) -> str:
    return window.text.get("1.0", "end")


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


def _observe_download(motor, monkeypatch, *, before=None, after=None):
    """Observe the immutable write before queueing or after a validated acknowledgement."""
    client = motor._sdo_gated
    submit = client.submit_download

    def observe(request):
        if before:
            before(request)
        submit(request)
        if after:
            after(request)

    monkeypatch.setattr(client, "submit_download", observe)
