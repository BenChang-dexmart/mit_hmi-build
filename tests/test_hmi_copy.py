# ruff: noqa: F811  (fixtures from test_hmi are also test arguments)

import threading

import pytest
from test_hmi import (  # noqa: F401
    _OTHER_FILE,
    REFUSED_LEVEL,
    V101,
    _cells,
    _click,
    _click_heading,
    _compare,
    _connect,
    _copy,
    _copy_dialog,
    _descendants,
    _downloads,
    _drive,
    _drive_of,
    _engineer_row,
    _held_read,
    _keypad_behind_a_queued_driver_file_change,
    _labelled,
    _press,
    _pump,
    _until,
    app,
    copy_bus,
    multi,
)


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
    assert dialog.targets.set("7", "plan") == "寫入 3，拒絕 0"
    assert dialog.targets.set("8", "plan") == "寫入 2，拒絕 0"
    assert dialog.status.cget("text") == "未勾選但不同 1 列"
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
    assert dialog.table.rows() == () and pid not in dialog.selected and dialog.go_btn.instate(["disabled"])
    assert dialog.status.cget("text") == "存取等級已變更，請重新比較。"  # why the table is empty
    dialog.destroy()


@pytest.mark.parametrize("level", [0, 3])
def test_copy_refuses_a_row_the_targets_own_file_keeps_back(app, copy_bus, level):
    """06-27 is named on the source and node 7. Node 8 reserves it, so the copy skips it at both levels."""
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
    assert dialog.targets.set("8", "plan") == "寫入 0，拒絕 1"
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


@pytest.mark.parametrize("level", [0, 3])
def test_copy_leaves_out_a_row_that_only_the_targets_file_marks_engineer_level(app, copy_bus, level):
    drives = copy_bus.connect("6-7", firmware={6: "B01VDU2V0401", 7: "B01VDU2V0402"})
    drives[6].eep[(1, 7)], drives[7].eep[(1, 7)] = 5, 1
    app.set_access_level(level)
    assert app.controller.motors[6].catalog["01-07"].lv != "1"
    assert app.controller.motors[7].catalog["01-07"].lv == "1"
    dialog = _copy_dialog(app)
    _press(dialog.targets, "7")
    _compare(app, dialog)
    assert _cells(dialog.table.right, "01-07") == (["✕ 1"] if level == 0 else ["1 → 5"])
    if dialog.go_btn.instate(["!disabled"]):
        _copy(app, dialog)
    assert drives[7].eep[(1, 7)] == (1 if level == 0 else 5)
    dialog.destroy()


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
    reserved, ahead of the write. The confirmation applies only to the original file."""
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


def test_copy_to_accepts_engineer_rows_at_every_level(multi, monkeypatch, tmp_path):
    from dexmart_hmi import copy_params, copy_plan

    monkeypatch.setattr(copy_params, "backup_dir", lambda: tmp_path)
    target, drive = multi.controller.motors[7], _drive_of(multi, 7)
    old = drive.eep[(1, 23)]
    rep = copy_params.copy_to({"01-04": 3500, "01-23": old + 5}, target, "t")
    assert (rep.written, rep.not_run) == (2, 0) and copy_plan.succeeded(rep)
    assert drive.eep[(1, 4)] == 3500 and drive.eep[(1, 23)] == old + 5
    drive.eep[(1, 4)], drive.eep[(1, 23)] = 3000, old
    multi.controller.access_level = 3

    def drop():
        if drive.eep[(1, 4)] == 3500:
            multi.controller.access_level = 0
        return False

    during = copy_params.copy_to({"01-04": 3500, "01-23": old + 5}, target, "during", stop=drop)
    assert during.written == 2 and drive.eep[(1, 23)] == old + 5
    assert multi.controller.access_level == 0 and copy_plan.succeeded(during)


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
    assert dialog.targets.set("7", "plan") == "寫入 1，拒絕 0"
    menu = dialog.menus[1]
    menu.button.event_generate("<ButtonPress-1>")
    app.update()
    _press(menu.tree, "01-04")
    assert dialog.go_btn.instate(["disabled"]) and dialog.table.rows() == ()
    assert dialog.targets.set("7", "plan") == ""  # the counts belonged to the old comparison
    _compare(app, dialog)
    assert dialog.table.rows() == () and dialog.targets.set("7", "plan") == "寫入 0，拒絕 0"
    assert dialog.go_btn.instate(["disabled"])  # nothing to write
    dialog.destroy()


def test_copy_selection_menus_stay_open_and_work_from_the_keyboard(app, copy_bus):
    copy_bus.connect("6-7")
    app.access_level = 3
    dialog = _copy_dialog(app)
    catalog = app.motor.catalog
    assert list(dialog.menus) == sorted({int(pid[:2]) for pid in catalog})
    assert dialog.menus[9].button.cget("text").endswith("  0/32")  # communication: all left out
    assert dialog.selected.isdisjoint({"01-07", "09-19"}) and "01-04" in dialog.selected
    menu = dialog.menus[3]
    assert menu.button.cget("text") == "03 Speed  15/32"  # 03-16..03-32 are reserved: left out until ticked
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
    assert (
        dialog.selected.isdisjoint({"03-01", "03-02"}) and menu.popup is not None
    )  # still open after two ticks
    assert menu.button.cget("text") == "03 Speed  13/32" and _cells(menu.tree, "03-02")[0] == "☐"
    menu.tree.event_generate("<Return>")
    app.update()
    assert menu.popup is None and app.focus_get() is menu.button
    comm = dialog.menus[9]
    comm.button.event_generate("<ButtonPress-1>")
    app.update()
    _press(comm.tree, "09-19")
    assert "09-19" not in dialog.selected  # the node id is never copied
    _labelled(comm.popup, "全選").invoke()
    assert {pid for pid in set(catalog) - dialog.selected if pid.startswith("09-")} == {
        "09-19",
        "09-23",
        "09-24",
        "09-25",
    }
    assert comm.button.cget("text").endswith("  28/32") and comm.popup is not None
    _labelled(comm.popup, "清除").invoke()
    assert comm.button.cget("text").endswith("  0/32")
    dialog.event_generate("<ButtonPress-1>", x=5, y=5)  # a click elsewhere in the window closes the list
    app.update()
    assert comm.popup is None
    reserved = next(pid for pid, e in catalog.items() if e.unnamed and pid.startswith("06-"))
    io = dialog.menus[6]
    io.button.event_generate("<ButtonPress-1>")
    app.update()
    _labelled(io.popup, "清除").invoke()
    assert reserved not in dialog.selected
    _press(io.tree, reserved)
    assert reserved in dialog.selected
    _labelled(io.popup, "清除").invoke()
    assert reserved not in dialog.selected
    io.close()
    dialog.set_targets({7})
    _labelled(dialog, "全選").invoke()
    assert dialog.selected == {c.id for m in dialog.menus.values() for c in m.choices if c.kind == "free"}
    _labelled(dialog, "清除").invoke()
    assert not dialog.selected
    dialog.compare()
    assert not dialog.busy and dialog.comparison is None and "未勾選" in dialog.status.cget("text")
    dialog.destroy()


def test_copy_selection_menus_lock_reserved_rows_at_access_level_0(app, copy_bus):
    copy_bus.connect("6-7")
    dialog = _copy_dialog(app)
    reserved = next(pid for pid, e in app.motor.catalog.items() if e.unnamed and pid.startswith("06-"))
    assert dialog.menus[3].button.cget("text") == "03 Speed  15/32"
    assert dialog.menus[9].button.cget("text").endswith("  0/32")
    io = dialog.menus[6]
    io.button.event_generate("<ButtonPress-1>")
    app.update()
    _press(io.tree, reserved)
    assert reserved not in dialog.selected
    _labelled(io.popup, "清除").invoke()
    assert reserved not in dialog.selected
    comm = dialog.menus[9]
    comm.button.event_generate("<ButtonPress-1>")
    app.update()
    _labelled(comm.popup, "全選").invoke()
    assert {pid for pid in set(app.motor.catalog) - dialog.selected if pid.startswith("09-")} == {"09-19"} | {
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
    assert _cells(dialog.table.right, "02-01") == ["✕ 0"]
    assert dialog.targets.set("7", "plan") == "寫入 1，拒絕 1"
    _press(dialog.table.left, "02-01")
    assert _cells(dialog.table.left, "02-01")[0] == "☐"
    assert "off" in dialog.table.left.item("02-01", "tags")
    _click_heading(dialog.table.left)
    assert dialog.go_btn.instate(["disabled"]) and dialog.unticked == {"01-04"}
    _click_heading(dialog.table.left)
    assert _cells(dialog.table.left, "02-01")[0] == "☐"
    dialog.table.select("02-01")
    app.update()
    assert "20000 超出範圍 1～10000" in dialog.detail.get("1.0", "end")
    _copy(app, dialog)
    assert (drives[7].eep[(1, 4)], drives[7].eep[(2, 1)]) == (3500, 0)
    (report,) = dialog.reports
    assert (report.written, report.refused, report.diff) == (1, 1, [])
    dialog.destroy()


def test_copy_window_at_its_minimum_size_shows_three_rows_with_four_targets(app, copy_bus):
    drives = copy_bus.connect("6-10")
    drives[6].eep[(1, 4)], drives[6].eep[(2, 1)], drives[6].eep[(3, 5)] = 3500, 800, 200
    dialog = _copy_dialog(app)
    dialog.set_targets({7, 8, 9, 10})
    _compare(app, dialog)
    dialog.geometry("{}x{}".format(*dialog.minsize()))
    app.update()
    tree = dialog.table.left
    _x, y, _w, h = tree.bbox(tree.get_children()[2], "id")
    assert y + h <= tree.winfo_height()
    dialog.destroy()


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
