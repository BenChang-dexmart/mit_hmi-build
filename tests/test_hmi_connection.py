# ruff: noqa: F811  (fixtures from test_hmi are also test arguments)

import threading
from types import SimpleNamespace

import pytest
from test_hmi import (  # noqa: F401
    V101,
    _cancel_the_chooser,
    _candidate_probe,
    _chooser_driver,
    _connect,
    _downloads,
    _drive,
    _failed_search_errors,
    _gs_usb_adapters,
    _pump,
    _refuse_on_error,
    _search_dialog,
    _stopped_on_a_candidate,
    _until,
    app,
    copy_bus,
    mock_search,
    multi,
)

from dexmart.errors import (
    TransportError,
)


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
    params.tree.selection_set("01-01")
    params._show_desc()
    params.edit("01-01")
    calcs = [w for w in app.winfo_children() if type(w).__name__ == "CalcDialog"]
    assert not warned and params.desc.cget("text") == "01-01"
    (keypad,) = calcs
    assert keypad.title() == "01-01"
    keypad.target.set("ram")
    keypad.display.set("29")
    keypad._ok()
    _until(app, lambda: _drive(app).ram.get((1, 1)) == 29)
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
    window.write_all()
    _until(multi, lambda: drive.eep[(1, 4)] == old + 1)
    _pump(multi, 0.5)
    assert "工程級參數 1 個不會寫入" in asked[0] and drive.eep[(1, 23)] == calibration
    window.tree.selection_set("01-23")
    window._write_one(None)
    _until(multi, lambda: drive.eep[(1, 23)] == calibration + 5)
    assert not warned and len(asked) == 2
    assert multi.hidden_ids(multi.motor.catalog) >= {"01-01", "01-23", "07-21"}
    multi.set_access_level(3)
    assert not multi.hidden_ids(multi.motor.catalog)
    assert window.tree.set("01-23", "name") == multi.motor.catalog["01-23"].name  # the open window follows
    window.destroy()


@pytest.mark.parametrize("level", [0, 3])
def test_reserved_single_writes_and_batch_exclusion(multi, monkeypatch, level):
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
    window = FileWindow(multi, "other.json", {"eep": Snapshot("eep", {"01-04": old + 1, "06-27": 50})})
    window.write_all()
    _until(multi, lambda: drive.eep[(1, 4)] == old + 1)
    _pump(multi, 0.5)
    assert "參數檔標為保留的參數 1 個不會寫入" in asked[0] and drive.eep[(6, 27)] == 0
    multi.set_access_level(level)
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
    assert not warned and not errors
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
    # Quitting before the worker's close ends is the next version's case (codex-stop-next).
    _until(app, lambda: app.controller is None and not app._stops.pending, 30)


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


@pytest.mark.parametrize("stage", ["opening", "awaiting_delivery"])
def test_quit_releases_a_connection_that_tk_never_claimed(app, monkeypatch, stage):
    from dexmart import Controller

    controller = Controller.mock()
    opened, release, queued = threading.Event(), threading.Event(), threading.Event()
    closed = []
    close = controller.close

    def open_bus(*args):
        opened.set()
        assert release.wait(5)
        return controller

    def record_close():
        closed.append(True)
        close()

    monkeypatch.setattr(controller, "close", record_close)
    monkeypatch.setattr("dexmart_hmi.app._open_controller", open_bus)
    try:
        app.connect()
        assert opened.wait(2)
        app.worker.submit(queued.set)
        if stage == "awaiting_delivery":
            release.set()
            assert queued.wait(3)  # open_bus result is queued, with no Tk pump in between
        assert app.controller is None
        with monkeypatch.context() as patch:
            patch.setattr(app, "destroy", lambda: None)
            app._quit()
        release.set()
        app.worker._thread.join(2)
        assert not app.worker._thread.is_alive()
        if stage == "opening":
            assert not controller.transport.sent  # no scan after quit while opening the adapter
        assert closed == [True] and controller.transport.closed
        assert not controller.session._thread.is_alive()
        assert app.controller is None and app.worker.idle()
        assert queued.is_set() == (stage == "awaiting_delivery")
    finally:
        release.set()
        close()


def test_quit_preserves_queued_cleanup_and_rejects_late_jobs(app, monkeypatch):
    from dexmart_hmi.worker import JobCancelled

    entered, release = threading.Event(), threading.Event()
    calls = []

    def hold():
        entered.set()
        release.wait(5)

    app.worker.submit(hold)
    assert entered.wait(2)
    app.worker.submit(lambda: calls.append("ordinary"))
    app.worker.submit(lambda: calls.append("cleanup"), lambda _: calls.append("tk"), keep=True)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(app, "destroy", lambda: None)
            app._quit()
            app._quit()
    finally:
        release.set()
    app.worker._thread.join(2)
    assert not app.worker._thread.is_alive()
    assert calls == ["cleanup"] and app.worker.idle()
    with pytest.raises(JobCancelled):
        app.worker.submit(lambda: calls.append("late"))


def test_quit_cancels_root_and_child_timers_before_destroy(app, monkeypatch):
    pending = []
    timers = [app.after(60000, lambda: None), app.body.after(60000, lambda: None)]
    with monkeypatch.context() as patch:
        patch.setattr(app, "destroy", lambda: pending.extend(app.tk.splitlist(app.tk.call("after", "info"))))
        app._quit()
    assert set(timers).isdisjoint(pending)


def test_help_contact(app, monkeypatch):
    opened = []
    monkeypatch.setattr("webbrowser.open", opened.append)
    menu = app.nametowidget(str(app.cget("menu")))
    help_menu = app.nametowidget(str(menu.entrycget("end", "menu")))
    index = help_menu.index("使用說明書") + 1
    assert help_menu.entrycget(index, "label") == "聯絡我們"
    help_menu.invoke(index)
    assert opened == ["https://www.dexmart.com.tw/contact"]


def test_hidden_enum_keeps_range_without_legend(app, monkeypatch):
    from dataclasses import replace

    from test_hmi import _keypads

    _connect(app)
    catalog = app.motor.catalog
    monkeypatch.setitem(catalog, "01-01", replace(catalog["01-01"], enum={1: "Private choice"}))
    app.pages["params"].edit("01-01")
    (keypad,) = _keypads(app)

    def texts(parent):
        for child in parent.winfo_children():
            if "text" in child.configure():
                yield str(child.cget("text"))
            yield from texts(child)

    labels = list(texts(keypad))
    assert "範圍 0 ~ 65535" in labels
    assert all("Private choice" not in label and catalog["01-01"].name not in label for label in labels)
    keypad.destroy()
