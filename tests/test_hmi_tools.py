# ruff: noqa: F811  (fixtures from test_hmi are also test arguments)

import re
import threading
import tkinter

import pytest
from test_hmi import (  # noqa: F401
    FWD,
    _all_widgets,
    _chooser_driver,
    _connect,
    _drag_log_scrollbar,
    _entry,
    _fd_count,
    _gate_mit_start,
    _group,
    _hmi_mit_threads,
    _log_text,
    _logo_path,
    _net_io,
    _net_io_x_download,
    _page,
    _press_enter,
    _press_in_search,
    _pump,
    _radio,
    _recorder,
    _run_list,
    _search_dialog,
    _stop_while_confirming,
    _tagged,
    _target,
    _until,
    app,
    multi,
)

from dexmart_hmi.minimaster import Holder


@pytest.mark.parametrize("stop", ["esc", "net_io", "disconnect"])
@pytest.mark.parametrize("script", [False, True])
def test_minimaster_motion_is_not_sent_when_a_stop_came_during_its_confirm(
    multi, monkeypatch, tmp_path, stop, script
):
    rec = _recorder(multi, monkeypatch)
    _page, drive = _net_io(multi, {(9, 1): FWD}, x=0, shown=False)
    multi.access_level = 3
    win, m = multi.minimaster, multi.controller.motors[6]
    monkeypatch.setattr(multi, "confirm", _stop_while_confirming(multi, rec, stop))
    if script:
        path = tmp_path / "netio.CL"
        path.write_text(f"CMD {_net_io_x_download(6, 1)}\n")
        _run_list(win, path)
    else:
        win.send_frame(_net_io_x_download(6, 1))
    _until(multi, lambda: rec.errors and not win.in_flight)
    _pump(multi, 0.3)
    assert rec.asked and drive.od[(0x3014, 0)] == 0 and not m.net_io_on
    assert any("已按停止" in e for e in rec.errors)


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
        monkeypatch.setattr(m, "enable", lambda m=m, **kwargs: fcs.append(m.node))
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


@pytest.mark.parametrize("submitted", [False, True])
def test_mit_group_emergency_stop_during_enable_disables_both(multi, monkeypatch, submitted):
    from dexmart import mit

    page, _asked = _group(multi, monkeypatch)
    m7 = multi.controller.motors[7]
    real = m7.enable
    entered, stopped = threading.Event(), threading.Event()

    def late_enable(**kwargs):
        if submitted:
            real(**kwargs)
        entered.set()
        stopped.wait(5)
        if not submitted:
            real(**kwargs)

    monkeypatch.setattr(m7, "enable", late_enable)
    drives = multi.controller.transport.drives
    start = {node: len(drives[node].mit_frames) for node in (6, 7)}
    page.enable()
    _until(multi, entered.is_set)
    multi.emergency_stop()
    stopped.set()
    assert page.active()
    _until(multi, lambda: not page._job)
    _pump(multi, 0.3)
    for node in (6, 7):
        frames = drives[node].mit_frames[start[node] :]
        assert frames.count(mit.ENTER_MOTOR_MODE) == int(node == 6 or submitted)
        assert mit.EXIT_MOTOR_MODE in frames
        assert mit.ENTER_MOTOR_MODE not in frames[frames.index(mit.EXIT_MOTOR_MODE) :]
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

    def late_enable(**kwargs):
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
    monkeypatch.setattr(m7, "enable", lambda **kwargs: fcs.append(7) or real_enable7(**kwargs))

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

    def held_enable(**kwargs):  # node 7's FC waits while node 6 streams; longer than the trip check below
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
            lambda m=None: Holder.MULTI_DRIVE if m is m7 else real_holder(m),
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
    monkeypatch.setattr("dexmart_hmi.params_page.offline_files", lambda: ({}, ""))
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
