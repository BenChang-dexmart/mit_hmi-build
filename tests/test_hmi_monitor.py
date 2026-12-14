# ruff: noqa: F811  (fixtures from test_hmi are also test arguments)

import threading

import pytest
from test_hmi import (  # noqa: F401
    _READ_1001,
    _READ_6041,
    FWD,
    V101,
    _blinks,
    _block_once_after_the_call,
    _cells,
    _click_row,
    _compare,
    _connect,
    _copy,
    _copy_dialog,
    _double_click_param,
    _download_count,
    _downloads,
    _downloads_before_pausing_the_blocked_line,
    _drive,
    _drive_info,
    _drive_info_notes,
    _drive_info_window,
    _fd_sent,
    _file_row_write,
    _hold_worker,
    _keypads,
    _md_jog_ready,
    _minimaster_cia402,
    _modal_dialogs,
    _multidrive_frame,
    _net_io,
    _net_io_x_download,
    _page,
    _press,
    _pump,
    _queue_page_change,
    _Ram,
    _recorder,
    _run_list,
    _sent_like,
    _text,
    _toolbar_tip,
    _until,
    _write_on_worker,
    _x_frames,
    app,
    copy_bus,
    multi,
)

from dexmart_hmi.minimaster import ListState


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


def test_file_row_write_is_not_sent_when_the_level_drops_at_its_last_checks(multi, monkeypatch):
    drive, window = _file_row_write(multi, monkeypatch, lambda: setattr(multi, "access_level", 0))
    _click_row(multi, window, "06-27")
    assert drive.eep[(6, 27)] != 51
    window.destroy()


def test_file_row_write_is_not_sent_after_an_emergency_stop_at_its_last_checks(multi, monkeypatch):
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


def test_keypad_write_is_not_sent_after_an_emergency_stop_at_its_last_checks(app, monkeypatch):
    _connect(app)
    for kind in ("showwarning", "showinfo", "showerror"):
        monkeypatch.setattr(f"tkinter.messagebox.{kind}", lambda *a, **k: None)
    m, drive = app.motor, _drive(app)
    drive.max[(6, 27)] = 99
    app.set_access_level(3)
    app.pages["params"].edit("06-27")
    _pump(app, 0.5)
    (keypad,) = _keypads(app)
    check_mask = m._check_mask

    def stop_lands(*args):
        app.stop_gen += 1
        return check_mask(*args)

    monkeypatch.setattr(m, "_check_mask", stop_lands)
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


def test_drive_info_leaves_out_the_support_rows(app):
    _connect(app)
    text = _drive_info(app)
    assert "Device name (1008h)" in text and "Firmware (100Ah)" in text
    for row in ("型號：", "型號來源", "韌體已驗證", "可控制", "Error register", "Heartbeat"):
        assert row not in text


def test_hardware_version_shows_its_letter():
    from dexmart_hmi.app import hardware_label

    assert hardware_label("01") == "01（A 版）" and hardware_label("2") == "2（B 版）"
    assert hardware_label("26") == "26（Z 版）"
    assert [hardware_label(v) for v in ("0", "27", "UNKNOWN", "B", "")] == ["0", "27", "UNKNOWN", "B", ""]


def test_drive_info_at_level_0_reads_no_hweep(app, monkeypatch):
    _connect(app)
    reads = []
    monkeypatch.setattr(app.motor, "read_hw_info", lambda: reads.append(1))
    assert "HWEEP" not in _drive_info(app) and reads == []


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
    shown = []
    monkeypatch.setattr("dexmart_hmi.pages.DriveInfoWindow", lambda *a: shown.append(a))
    app.show_info()
    app.access_level = 0
    lowered.set()
    _until(app, lambda: app._hweep_window, 30.0)
    assert shown == [] and "HWEEP" not in app._hweep_window.text.get("1.0", "end-1c")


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


def test_drive_info_shows_the_hardware_letter(app):
    _connect(app)
    assert "Hardware (1009h): 02（B 版）" in _drive_info(app)


def test_drive_info_shows_the_serial_number_or_a_dash(app):
    _connect(app)
    assert "SN (3082h): —" in _drive_info(app)
    _drive(app).strings[0x3082] = "2036I04A0020"
    assert "SN (3082h): 2036I04A0020" in _drive_info(app)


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


def test_drive_info_page_above_the_file_max_is_written_at_the_level_the_window_needs(app, monkeypatch):
    """User 2026-12-10: access level 3 keeps no file range; below it the SDK still refuses the page
    (tests/test_monitor_features.py)."""
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda *_a, **_k: True)
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda *_a, **_k: None)
    _connect(app)
    window = _drive_info_window(app)
    window.page.set("Page4")
    window._page_picked()
    _until(app, lambda: _drive(app).ram[(9, 17)] == 4, 30.0)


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


@pytest.mark.parametrize("change", ["watchdog", "level"])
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
    else:
        app.access_level = 0
        win.start_list()
        assert len(rec.asked) == 1 and "存取等級 3" in rec.errors.pop()
    _pump(app, 0.4)
    assert len(drive.mit_frames) == sent and win.list_state is ListState.PAUSED


def test_basic_drive_info_reflows_long_paths_without_hiding_text(app, monkeypatch):
    from pathlib import Path

    from dexmart import driverlist

    _connect(app)
    app.deiconify()
    folder = Path("/tmp") / ("long_path_" * 15)
    monkeypatch.setattr(driverlist, "EXTERNAL_DIR", folder)
    fixed = []
    monkeypatch.setattr("tkinter.messagebox.showinfo", lambda *a, **kw: fixed.append(a))
    app.show_info()
    _until(app, lambda: fixed or app._hweep_window)
    assert not fixed
    window = app._hweep_window
    text = window.text
    content = text.get("1.0", "end-1c")
    assert str(folder) in content and "HWEEP" not in content
    assert str(text.cget("state")) == "disabled"

    def rows(width):
        window.geometry(f"{width}x320")
        app.update()
        return int(text.tk.call(text, "count", "-update", "-displaylines", "1.0", "end"))

    wide = rows(960)
    assert rows(420) > wide
    assert window.bar.winfo_ismapped()
    text.yview_moveto(1)
    app.update()
    assert text.yview()[1] == 1
    assert rows(960) == wide
    assert text.get("1.0", "end-1c") == content
