"""Access level 3 in the HMI (Chaim 2026-12-10: no limits after the password): the interlocks between the
windows and the windows' own ranges are lifted, each still in force below level 3, and the stops run as
before. Mock only."""
# ruff: noqa: F811  (the fixtures are imported from test_hmi and named again as each test's argument)

import time
from types import SimpleNamespace

import pytest
from test_hmi import (  # noqa: F401  (app, multi and cia are fixtures)
    FWD,
    _connect,
    _drive,
    _enable,
    _enable_mode,
    _jg_sent,
    _md_jog_ready,
    _minimaster_holds_node_6,
    _multidrive_frame,
    _net_io,
    _net_io_x_download,
    _page,
    _pump,
    _ready,
    _recorder,
    _run_list,
    _set,
    _until,
    app,
    cia,
    multi,
)
from test_od_tab import _dictionary, _show, _write_object

from dexmart import mit, multidrive, sdo
from dexmart.driverlist import driver_file_for
from dexmart.params import ParamId
from dexmart.snapshot import Snapshot
from dexmart_hmi import od_page, pages
from dexmart_hmi.minimaster import Holder, ListState

FW = "OMS2MD1V100b 2026070210T11"


def test_level_3_sets_the_sdk_flag_at_connect_and_a_lower_level_takes_it_back(app):
    app.set_access_level(3)
    _connect(app)
    assert app.unrestricted and app.controller.unrestricted and app.motor.unrestricted
    app.set_access_level(0)
    assert not app.unrestricted and not app.controller.unrestricted and not app.motor.unrestricted
    app.set_access_level(3)
    assert app.motor.unrestricted


@pytest.mark.parametrize("target", ["ram", "default", "min", "max"])
def test_non_eep_json_shows_and_compares_its_target_without_writes(app, monkeypatch, tmp_path, target):
    _connect(app)
    app.set_access_level(3)
    path = tmp_path / "snapshot.json"
    Snapshot(target, {"01-04": 24}).save_json(path)
    monkeypatch.setattr(pages.filedialog, "askopenfilename", lambda **_kw: str(path))
    asked, compared, messages = [], [], []
    monkeypatch.setattr(app, "ask", lambda *args, **_kw: asked.append(args) or False)
    monkeypatch.setattr(app, "info", lambda _title, message, **_kw: messages.append(message))

    def read_all(table):
        compared.append(table)
        return Snapshot(table, {"01-04": 25})

    app.pages["params"].open_file()
    [window] = [child for child in app.winfo_children() if isinstance(child, pages.FileWindow)]
    assert str(window.tree.set("01-04", target)) == "24"
    assert window.tree.set("01-04", "eep") == ""
    write, compare = window.drive_buttons
    assert write.instate(["disabled"]) and compare.instate(["!disabled"])
    window.tree.selection_set("01-04")

    def unexpected_job(*_args, **_kwargs):
        pytest.fail("a write action submitted a job from a non-EEP snapshot")

    with monkeypatch.context() as blocked:
        blocked.setattr(app, "run", unexpected_job)
        window._write_one(None)
        window.write_all()
    assert not asked

    monkeypatch.setattr(window, "_bound_motor", lambda: SimpleNamespace(read_all=read_all))
    compare.invoke()
    _until(app, lambda: bool(messages))
    assert compared == [target]
    assert "diff" in window.tree.item("01-04", "tags")
    window.destroy()


def test_net_io_opens_beside_a_minimaster_run_at_level_3_and_esc_still_clears_x(multi, monkeypatch):
    """Chaim 2026-12-10 item 2: after Mini-Master ran, the Net IO window stayed refused."""
    rec = _minimaster_holds_node_6(multi, monkeypatch)
    drive6 = multi.controller.transport.drives[6]
    assert multi.access_level == 0
    multi.netio.show()
    _pump(multi, 0.2)
    assert multi.netio.state() == "withdrawn" and "Esc" in rec.warnings[-1]
    multi.access_level = 3
    multi.netio.show()
    _pump(multi, 0.5)
    assert multi.netio.state() == "normal"
    multi.emergency_stop()
    _until(multi, lambda: drive6.od[(0x3014, 0)] == 0 and not multi.stopping())


def test_ram_01_11_is_written_while_cia402_holds_at_level_3_and_esc_still_disables(cia):
    """Chaim 2026-12-10 item 3: the RAM 01-11 write was refused while CiA 402 held the drive."""
    app = cia.app
    drive = _ready(cia)
    _enable(cia)
    app.pages["params"].edit("01-11")
    _pump(app, 0.5)
    [keypad] = [w for w in app.winfo_children() if isinstance(w, pages.CalcDialog)]
    keypad.target.set("ram")
    keypad._key("2")
    keypad._ok()
    _pump(app, 0.5)
    assert drive.ram[(1, 11)] == 5 and "CiA 402" in cia.warnings[-1]
    app.access_level = 3
    keypad._ok()
    _until(app, lambda: drive.ram[(1, 11)] == 2, 30.0)
    assert not cia.errors
    app.emergency_stop()
    _until(app, lambda: drive.controlwords[-1] == 0x00 and not app.stopping())


def test_a_controlword_typed_in_the_od_tab_is_written_beside_a_minimaster_run(multi, monkeypatch):
    """Chaim 2026-12-10 item 3: controlword = 6 was refused. Mini-Master holds node 6 through Net IO X here,
    which refused the write twice: the window interlock and the SDK's "Net IO control is on"."""
    app = multi
    od = _show(app)
    _minimaster_holds_node_6(app, monkeypatch)
    app.set_access_level(3)
    drive6 = app.controller.transport.drives[6]
    drive6.ram[(1, 11)] = 5
    _write_object(app, od, "6040", "6", monkeypatch)
    _until(app, lambda: drive6.controlwords and drive6.controlwords[-1] == 0x06)
    app.emergency_stop()
    _until(
        app, lambda: drive6.od[(0x3014, 0)] == 0 and drive6.controlwords[-1] == 0x00 and not app.stopping()
    )


def test_minimaster_sends_beside_another_window_and_changes_the_mode_of_a_node_it_runs(multi, monkeypatch):
    rec = _recorder(multi, monkeypatch)
    page, drive6 = _net_io(multi, {(9, 1): FWD})
    assert multi.netio.state() == "normal"
    multi.access_level = 3
    mm = multi.minimaster
    mm.send_frame(_net_io_x_download(6, 1))
    _until(multi, lambda: drive6.od[(0x3014, 0)] == 1 and not mm.in_flight)
    assert mm.holds(multi.controller.motors[6]) and not rec.errors
    ram_01_11_to_2 = sdo.download_u16_request(*ParamId.parse("01-11").address("ram"), 2)
    mm.send_frame(f"606#{ram_01_11_to_2.hex().upper()}")
    _until(multi, lambda: drive6.ram[(1, 11)] == 2 and not mm.in_flight)
    assert not rec.errors
    multi.emergency_stop()
    _until(multi, lambda: drive6.od[(0x3014, 0)] == 0 and not multi.stopping())


def test_the_axis_switches_while_cia402_is_enabled_at_level_3_and_esc_still_disables(multi, monkeypatch):
    """The language change stays refused: its rebuild would drop the window that holds the enabled drive."""
    from dexmart_hmi.i18n import lang

    rec = _recorder(multi, monkeypatch)
    drive6 = _ready(rec)
    _enable(rec)
    multi.select_axis(7)
    _pump(multi, 0.2)
    assert multi.motor.node == 6 and "CiA 402" in rec.warnings[-1]
    multi.access_level = 3
    warned = len(rec.warnings)
    multi.set_language("en")
    _pump(multi, 0.2)
    assert lang() == "zh_TW" and len(rec.warnings) == warned + 1 and "CiA 402" in rec.warnings[-1]
    multi.select_axis(7)
    _until(multi, lambda: multi.motor.node == 7)
    _pump(multi, 0.5)
    assert multi.controller.motors[6].cia402().enabled
    multi.emergency_stop()
    _until(multi, lambda: drive6.controlwords[-1] == 0x00 and not multi.stopping())


def test_language_change_stays_refused_at_level_3_while_a_minimaster_list_waits_in_its_delay(
    app, monkeypatch, tmp_path
):
    """Codex d80bd09 (1): the rebuild reset the list, so the FREE on its next line never went out."""
    from dexmart_hmi.i18n import lang

    rec, win, drive = _md_jog_ready(app, monkeypatch)
    path = tmp_path / "jog.CL"
    path.write_text(f"CMD 206#0A00003200\nDELAY 600\nCMD {_multidrive_frame(6, 'FREE')}\n")
    _run_list(win, path)
    _until(app, lambda: _jg_sent(drive) and not win.in_flight)
    app.set_language("en")
    _pump(app, 0.2)
    assert lang() == "zh_TW" and app.minimaster is win and "Mini-Master" in rec.warnings[-1]
    _until(app, lambda: win.list_state is ListState.LOADED)
    assert drive.rpdo_log[-1][1].get((0x3051, 1)) == multidrive.code("FREE")


def test_language_change_stays_refused_at_level_3_while_a_window_holds_motion_state(multi, monkeypatch):
    """Codex d80bd09 (7): the rebuild destroyed the Net IO window with an input on, past its close confirm."""
    from dexmart_hmi.i18n import lang

    rec = _recorder(multi, monkeypatch)
    page, drive6 = _net_io(multi, {(9, 1): FWD})
    multi.access_level = 3
    lite = multi.md_lite_window.page
    lite.driven.add(6)
    multi.set_language("en")
    _pump(multi, 0.2)
    assert lang() == "zh_TW" and multi.md_lite_window.page is lite and "Multi-Drive" in rec.warnings[-1]
    lite.driven.clear()
    page.x_vars[0].set(True)
    page.write()
    _until(multi, lambda: drive6.od[(0x3014, 0)] == 1 and page._drive_x == 1)
    multi.set_language("en")
    _pump(multi, 0.2)
    assert lang() == "zh_TW" and multi.netio.page is page and "Net IO" in rec.warnings[-1]
    multi.emergency_stop()
    _until(multi, lambda: drive6.od[(0x3014, 0)] == 0 and not multi.stopping())


def test_cia402_enable_stays_refused_at_level_3_while_a_homing_run_is_watched(cia):
    """Codex d80bd09 (2): the second Enable dropped the watch, and the timeout and travel guard had no run
    left to stop."""
    app = cia.app
    drive = _ready(cia)
    page, m = _page(app), app.motor
    _enable_mode(cia, "hm")
    app.access_level = 3
    page._hm_run = (m, time.monotonic(), 0, 30, 5000)
    asked = len(cia.asked)
    page.do_enable()
    assert len(cia.asked) == asked and "Disable Voltage" in cia.warnings[-1] and page._hm_run is not None
    words = len(drive.controlwords)
    page._homing_guard(m, 0x0337, -5001, time.monotonic() + 1)
    app.update()
    _until(app, lambda: drive.controlwords[words:] == [0x02])


def test_the_advanced_tools_run_while_a_net_io_input_is_on_at_level_3(multi, monkeypatch):
    from dexmart_hmi.app import AdvancedDialog

    rec = _recorder(multi, monkeypatch)
    page, _ = _net_io(multi, {(9, 1): FWD}, x=1)
    assert page.motion_on()
    dialog = AdvancedDialog(multi, multi)
    try:
        assert dialog._busy("IO", multi.motor) and "Net IO" in rec.warnings[-1]
        multi.access_level = 3
        assert not dialog._busy("IO", multi.motor)
    finally:
        dialog.destroy()


def test_cia402_enable_takes_a_limit_above_the_windows_own_and_a_new_mode_while_enabled_at_level_3(cia):
    app = cia.app
    drive = _ready(cia)
    page = _page(app)
    _set(page.vmax_inc, pages.VMAX_MAX + 1)
    page.do_enable()
    _pump(app, 0.3)
    assert f"1 ~ {pages.VMAX_MAX}" in cia.warnings[-1] and not app.motor.cia402().enabled
    app.access_level = 3
    _enable(cia)
    assert app.motor.cia402().max_velocity == pages.VMAX_MAX + 1
    app.access_level = 0
    page.pick_mode("pv")
    assert page.mode_key == "pp" and "Disable Voltage" in cia.warnings[-1]
    page.do_enable()
    assert "Disable Voltage" in cia.warnings[-1]
    app.access_level = 3
    page.pick_mode("pv")
    assert page.mode_key == "pv"
    page.do_enable()
    _until(app, lambda: drive.od[(0x6060, 0)] == 3 and not page._busy)
    assert not cia.errors and app.motor.cia402().state() == "operation_enabled"
    app.emergency_stop()
    _until(app, lambda: drive.controlwords[-1] == 0x00 and not app.stopping())


def test_pt_is_enabled_without_a_torque_cap_or_a_can_timeout_at_level_3(cia):
    app = cia.app
    drive = _ready(cia)
    page = _page(app)
    drive.ram[(5, 23)] = 0
    drive.od[(0x6072, 0)] = 0
    page.pick_mode("pt")
    page.do_enable()
    _until(app, lambda: cia.errors and not page._busy)
    assert "6072h" in cia.errors[-1] and page.torque_cap is None
    app.access_level = 3
    _enable(cia)
    assert page.torque_cap == int(page.torque_pm.get())
    app.emergency_stop()
    _until(app, lambda: drive.controlwords[-1] == 0x00 and not app.stopping())


def test_mit_fields_take_the_frame_range_and_the_bus_load_is_not_counted_at_level_3(app):
    _connect(app)
    app.open_mit()
    page = app.mit.page
    _until(app, lambda: app.motor.limits is not None)
    limits = app.motor.limits
    page.vars["vel"].set(10.0)
    with pytest.raises(ValueError, match="1.75"):
        page._target()
    assert app.mit_group.page.bus_refusal(1e6)
    app.access_level = 3
    assert page._target()[1] == 10.0 and app.mit_group.page.bus_refusal(1e6) == ""
    page.vars["kp"].set(limits.kp_max + 1)
    with pytest.raises(ValueError, match=f"{limits.kp_max:g}"):
        page._target()


def test_mit_stream_and_multi_drive_still_stop_on_esc_at_level_3(app, monkeypatch):
    monkeypatch.setattr(app, "confirm", lambda *a, **k: True)
    app.set_access_level(3)
    _connect(app)
    drive, page = _drive(app), app.mit.page
    page.enable()
    _until(app, lambda: page.streamer is not None and page.streamer.running and drive.enabled)
    app.emergency_stop()
    _until(app, lambda: not drive.enabled and not page.active() and not app.stopping())
    assert mit.EXIT_MOTOR_MODE in drive.mit_frames
    drive.ram[(1, 11)] = 2
    app.controller.nmt_start(6, confirm=True)
    md = app.motor.multidrive()
    md.prepare()
    md.svon(confirm=True)
    _until(app, lambda: drive.rpdo_log)
    app.emergency_stop()
    free = multidrive.code("FREE")
    _until(app, lambda: drive.rpdo_log[-1][1][(0x3051, 1)] == free and not app.stopping())


def test_only_mit_holds_an_axis_against_the_other_windows_at_level_3(multi, monkeypatch):
    motors = {6: multi.controller.motors[6]}
    group, md = multi.mit_group.page, multi.md_window.page
    multi.md_lite_window.page.driven = {6}
    monkeypatch.setattr(multi, "control_holder", lambda m=None: Holder.CIA402)
    assert "CiA 402" in group._held_refusal(motors) and md._other_driven() == {6}
    multi.access_level = 3
    assert group._held_refusal(motors) == "" and md._other_driven() == set()
    monkeypatch.setattr(multi, "control_holder", lambda m=None: Holder.MIT)
    assert "MIT" in group._held_refusal(motors)
    monkeypatch.setattr("tkinter.messagebox.showwarning", lambda *a, **k: None)
    assert multi.refuse_while_controlled("Configure", motors[6])
    multi.md_lite_window.page.driven = set()


def test_an_object_no_stop_covers_is_offered_for_writing_at_level_3_only():
    from dexmart.catalog import build_catalog
    from dexmart.params import load_params

    driver = driver_file_for(FW)
    catalog = build_catalog(driver, load_params())
    for free in (False, True):
        rows = {r.iid: r for r in od_page.build_rows(_dictionary(), driver, catalog, frozenset(), free)}
        assert (rows["3051:01"].write_range is not None) is free
        assert rows["1017"].write_range is not None


def test_a_limit_field_takes_what_its_object_holds_at_level_3():
    from dexmart_hmi import fields

    with pytest.raises(ValueError, match="1 ~ 10000"):
        fields.int_in("10001", 1, 10000, "vmax")
    assert fields.int_in("10001", 1, 10000, "vmax", free=True) == 10001
    for text in ("0", str(fields.FREE_MAX + 1), "1.5", ""):
        with pytest.raises(ValueError):
            fields.int_in(text, 1, 10000, "vmax", free=True)


def test_closing_the_cia402_window_disables_the_axis_it_left_enabled(multi, monkeypatch):
    """Codex 60e7cfd (1): after an axis switch at level 3 the close stop went to the new, idle axis."""
    rec = _recorder(multi, monkeypatch)
    drive6 = _ready(rec)
    _enable(rec)
    multi.access_level = 3
    multi.select_axis(7)
    _until(multi, lambda: multi.motor.node == 7)
    multi.access_level = 0
    words = len(drive6.controlwords)
    multi.cia402._close()
    left = multi.controller.motors[6].cia402()
    _until(multi, lambda: drive6.controlwords[words:] == [0x00] and not left.enabled)
    assert multi.cia402.state() == "withdrawn" and not rec.errors


def test_closing_the_cia402_window_leaves_an_axis_minimaster_enabled(app, monkeypatch):
    """Codex 0d1c72c (1): the close stop went to every enabled axis, also one this window never enabled."""
    app.settings["nodes"] = "6-8"
    rec = _recorder(app, monkeypatch)
    drive6 = _ready(rec)
    _enable(rec)
    app.access_level = 3
    drive8, theirs = app.controller.transport.drives[8], app.controller.motors[8].cia402()
    drive8.ram[(1, 11)] = 5
    app.minimaster.send_frame("608#2B4060000F000000")  # Enable Operation
    _until(app, lambda: theirs.enabled and not app.minimaster.in_flight)
    app.select_axis(7)
    _until(app, lambda: app.motor.node == 7)
    words6, words8 = len(drive6.controlwords), len(drive8.controlwords)
    app.cia402._close()
    left = app.controller.motors[6].cia402()
    _until(app, lambda: drive6.controlwords[words6:] == [0x00] and not left.enabled)
    _pump(app, 0.3)
    assert theirs.enabled and drive8.controlwords[words8:] == [] and not rec.errors
    app.emergency_stop()
    _until(app, lambda: not theirs.enabled and not app.stopping())


def test_esc_reports_the_free_it_cannot_send_after_an_rpdo_was_written_in_the_od_tab(app, monkeypatch):
    """User 2026-12-11 (as A_HMI): the write goes out during the jog, with no FREE before it. Codex 0d1c72c
    (3b): Esc and the close then sent FREE through the RPDO as it was before the write. No FREE goes out now,
    and Esc names the node in the stop-not-confirmed report (whether FD stops Multi-Drive: UNKNOWN)."""
    rec, _win, drive = _md_jog_ready(app, monkeypatch)
    md = app.motor.multidrive()
    md.jog(60, confirm=True)
    _write_object(app, _show(app), "1400:02", "255", monkeypatch)
    _until(app, lambda: drive.od[(0x1400, 2)] == 255)
    assert md.running and len(drive.rpdo_log) == 1 and not rec.errors
    app.emergency_stop()
    _until(app, lambda: rec.errors)
    _pump(app, 0.3)
    assert len(drive.rpdo_log) == 1
    assert len(rec.errors) == 1 and "切斷馬達電源" in rec.errors[0]
    assert "Node 6" in rec.errors[0] and "FREE" in rec.errors[0]
    app.md_window.page.stop_all()
    assert "Node 6" in rec.errors[-1] and "ISTOP" in rec.errors[-1]
    app.md_window._close()
    assert len(rec.errors) == 3 and "FREE" in rec.errors[-1] and "Node 6" in rec.errors[-1]
    assert len(drive.rpdo_log) == 1


@pytest.mark.parametrize("stop", ["all_off", "emergency_stop"])
def test_the_net_io_window_asks_about_an_axis_it_left_with_a_run_input_on(multi, monkeypatch, stop):
    """Codex 60e7cfd (2): the axis switch at level 3 cleared what the window knew about node 6, so closing it
    skipped the confirm while that input still ran the motor."""
    from dexmart_hmi.i18n import lang

    rec = _recorder(multi, monkeypatch)
    page, drive6 = _net_io(multi, {(9, 1): FWD})
    multi.access_level = 3
    page.x_vars[0].set(True)
    page.write()
    _until(multi, lambda: drive6.od[(0x3014, 0)] == 1 and page._drive_x == 1)
    multi.select_axis(7)
    _until(multi, lambda: multi.motor.node == 7 and page._read_node == 7)
    multi.access_level = 0
    asked = []
    monkeypatch.setattr(multi, "ask", lambda *a, **k: bool(asked.append(a)))
    multi.netio._close()
    assert len(asked) == 1 and multi.netio.state() == "normal" and page.motion_on()
    multi.set_language("en")
    _pump(multi, 0.2)
    assert lang() == "zh_TW" and multi.netio.page is page and "Net IO" in rec.warnings[-1]
    page.all_off() if stop == "all_off" else multi.emergency_stop()
    _until(multi, lambda: drive6.od[(0x3014, 0)] == 0 and not multi.stopping())
    multi.netio._close()
    assert len(asked) == 1 and multi.netio.state() == "withdrawn" and not page.motion_on()


def test_zero_goes_out_when_the_level_drops_during_a_velocity_run(cia):
    """Codex 60e7cfd (5): the level drop took the preparation back, the zero was refused and the window sent a
    quick stop."""
    app = cia.app
    app.access_level = 3
    drive = _ready(cia)
    page = _page(app)
    _enable_mode(cia, "pv")
    _set(page.inputs["pv"], "400")
    page.do_setpoint()
    _until(app, lambda: drive.od[(0x60FF, 0)] == 400 and not page._busy)
    app.access_level = 0
    words = len(drive.controlwords)
    page.do_setpoint(zero=True)
    _until(app, lambda: drive.od[(0x60FF, 0)] == 0 and not page._busy)
    assert not cia.errors and drive.controlwords[words:] == []
    app.emergency_stop()
    _until(app, lambda: drive.controlwords[-1] == 0x00 and not app.stopping())


def test_disconnect_drops_level_3_and_the_next_connection_starts_at_level_0(app):
    """Codex 60e7cfd (7), user 2026-12-11: the password is asked again after a reconnect."""
    app.set_access_level(3)
    _connect(app)
    first = app.controller
    assert first.unrestricted and "3" in app.title()
    app.disconnect()
    _until(app, lambda: first.transport.closed)
    assert app.access_level == 0 and not app.unrestricted and app.title() == "Dexmart HMI"
    _connect(app)
    assert app.controller is not first and app.controller.access_level == 0
    assert not app.controller.unrestricted and not app.motor.unrestricted
