# ruff: noqa: F811  (fixtures from test_hmi are also test arguments)


import pytest
from test_hmi import (  # noqa: F401
    _CONTROL,
    _SHIFT,
    _all_widgets,
    _block_diagnosis,
    _blocked_first_call,
    _connect,
    _diag_refresh,
    _drive,
    _fail_reads,
    _fd_count,
    _gate_mit_start,
    _hmi_mit_threads,
    _io_state_colours,
    _listed,
    _mouse_click,
    _painted_and_plain,
    _pick_offline_file,
    _pump,
    _show_diag,
    _table_keypad,
    _until,
    _values,
    app,
    multi,
)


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


def test_limit_table_write_takes_a_value_outside_the_files_range(app, monkeypatch):
    """User 2026-12-10: access level 3, which a table write needs, keeps no file range (OMS2 01-11: file Max 5,
    MIT enum member 6). Below level 3 the SDK refuses it (tests/test_motor.py)."""
    d, drive, asked, errors = _table_keypad(app, monkeypatch, "01-11")
    d.display.set("6")
    d._ok()
    _until(app, lambda: drive.max[(1, 11)] == 6, 30.0)
    assert asked and not errors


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


@pytest.mark.parametrize("language", ["zh_TW", "en"])
def test_mit_long_status_keeps_stream_controls_visible(app, language):
    from tkinter.font import nametofont

    app.set_language(language)
    if language == "en":
        font = nametofont("TkDefaultFont", root=app)
        font.configure(size=round(font.cget("size") * 1.5))
    _connect(app)
    app.open_mit()
    page = app.mit.page
    app.update_idletasks()
    page.ready_text.configure(text="Node 6 未就緒 " * 18)
    for width in (940, 1280, 940):
        app.mit.geometry(f"{width}x600")
        app.update_idletasks()
        for button in (page.stream_btn, page.once_btn):
            assert button.winfo_ismapped()
            assert button.winfo_width() >= button.winfo_reqwidth()
            assert button.winfo_rootx() + button.winfo_width() <= page.winfo_rootx() + page.winfo_width()
