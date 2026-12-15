# ruff: noqa: F811  (fixtures from test_hmi are also test arguments)

import time
from types import SimpleNamespace

import pytest
from test_hmi import (  # noqa: F401
    ALM_RST,
    FWD,
    FakeBus,
    _capture_monitor_jobs,
    _connect,
    _net_io,
    _net_io_writes,
    _pump,
    _quiet,
    _until,
    app,
    multi,
)

from dexmart.frame import Frame
from dexmart_hmi import worker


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
    import dexmart_hmi.net_io_page as pages_mod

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

    import dexmart_hmi.monitor_page as pages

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


def test_net_io_fault_blocks_motion_but_allows_zero_and_rechecks(multi, monkeypatch):
    page, drive = _net_io(multi, {(9, 1): FWD})
    errors = []
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda *a, **k: errors.append(str(a)))
    written = _net_io_writes(monkeypatch, page.motor)
    drive.od[(0x3046, 1)] = 5
    drive.od[(0x3046, 2)] = 23
    page.x_vars[0].set(True)
    page.write()
    _until(multi, lambda: not page._sending)
    assert written == [] and "23" in str(errors) and "MIT" in str(errors)
    page.clear_ticks()
    page.write()
    _until(multi, lambda: not page._sending)
    assert written == [0]
    drive.od[(0x3046, 1)] = 0  # the alarm code alone can be stale
    page.x_vars[0].set(True)
    page.write()
    _until(multi, lambda: not page._sending)
    assert written == [0, 1]
