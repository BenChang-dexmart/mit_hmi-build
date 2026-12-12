# ruff: noqa: F811  (fixtures from test_hmi are also test arguments)

import time

from test_hmi import (  # noqa: F401
    _connect,
    _enable,
    _enable_mode,
    _log_rows,
    _log_text,
    _page,
    _pump,
    _ready,
    _recorder,
    _set,
    _spy,
    _until,
    app,
    cia,
    multi,
)

from dexmart.errors import (
    SdoTimeoutError,
)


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
