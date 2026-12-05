"""The OD tab (dexmart_hmi.od_page) on the mock drive: what it shows, what it reads, and that the only
frames it can cause on a write go through the 參數 page's keypad. Mock only."""
# ruff: noqa: F811  (the `app` fixture is imported from test_hmi and named again as each test's argument)

import contextlib
import threading
import time

import pytest
from test_hmi import (  # noqa: F401  (app and multi are fixtures)
    _connect,
    _drive,
    _group,
    _minimaster_holds_node_6,
    _net_io,
    _pump,
    _quiet,
    _recorder,
    _until,
    app,
    multi,
)

from dexmart import eds
from dexmart.driverlist import driver_file_for
from dexmart.errors import SdoAbortError
from dexmart_hmi import od_page
from dexmart_hmi.i18n import T
from dexmart_hmi.worker import JobCancelled

FW = "OMS2MD1V100b 2026070210T11"
OD_LABEL = "CANopen OD（物件字典）"
REFRESH_MS = od_page.REFRESH_MS


@pytest.fixture(autouse=True)
def no_refresh(monkeypatch):
    monkeypatch.setattr(od_page, "REFRESH_MS", 10_000_000)


def _dictionary():
    return eds.dictionary_for(FW)


def _rows(**kw):
    from dexmart.catalog import build_catalog
    from dexmart.params import load_params

    driver = driver_file_for(FW)
    args = {"driver": driver, "catalog": build_catalog(driver, load_params()), "locked": frozenset()}
    return od_page.build_rows(_dictionary(), **{**args, **kw})


def test_rows_name_parameters_from_the_parameter_file_and_mark_the_writable_ones():
    rows = {r.iid: r for r in _rows()}
    assert len([r for r in rows.values() if r.parent == ""]) == 156 and len(rows) == 156 + 1802
    obj = rows["3001"]
    assert (obj.label, obj.name, obj.type, obj.access, obj.entry) == (
        "3001h",
        "Dexmart - P1 Parameter Value",
        "ARRAY",
        "",
        None,
    )
    mode = rows["3001:0B"]
    assert (mode.label, mode.parent, mode.type, mode.access) == ("3001h:0B", "3001", "UNSIGNED16", "rww")
    assert mode.name == "01-11  M1: 控制模式" and mode.param == ("01-11", "eep")
    assert rows["303D:0B"].param == ("01-11", "ram") and rows["303D:0B"].name == mode.name
    assert (
        rows["300B:0B"].name == mode.name and rows["300B:0B"].param is None
    )  # default table: named, read-only
    assert rows["3008:02"].name == "Reserved" and rows["3008:02"].param is None  # the file has no name for it
    word = rows["6040"]
    assert (word.label, word.name, word.type, word.access) == ("6040h", "Controlword", "UNSIGNED16", "rww")
    assert word.entry is not None and word.param is None
    writable = {r.iid[:4] for r in rows.values() if r.param}
    assert writable == {f"{i:04X}" for i in (*range(0x3001, 0x300A), *range(0x303D, 0x3046))}


def test_rows_without_a_parameter_file_or_for_a_locked_parameter_keep_the_eds_name():
    bare = {r.iid: r for r in _rows(driver=None, catalog=None)}
    assert bare["3001:0B"].name == "M1: Control Mode" and bare["3001:0B"].param is None
    assert not [r for r in bare.values() if r.param]
    locked = {r.iid: r for r in _rows(locked=frozenset({"01-01"}))}
    assert (
        locked["3001:01"].name == "M1: Motor-Sensor Type"
    )  # the EDS is the customer's file; no DRIVERLIST name
    assert locked["3001:01"].param == ("01-01", "eep")  # the keypad path asks for the access level


def test_search_shows_objects_by_index_or_name():
    rows = _rows()

    def shown(text):
        return od_page.visible_rows(rows, text)

    assert shown("") is None and shown("   ") is None  # no filter
    assert shown("6040") == {"6040"} and shown("6040h") == {"6040"} and shown("0x6040") == {"6040"}
    beat = shown("heartbeat")  # 1017h by its EDS name, 09-29 by its parameter-file name in the five tables
    assert (
        {"1017", "3009", "3009:1D", "3045", "3045:1D"} <= beat and len(beat) == 11 and "3009:1C" not in beat
    )
    whole = shown("3001")
    assert "3001" in whole and "3001:0B" in whole and len(whole) == 34
    assert shown("3001:0b") == {"3001", "3001:0B"} and shown("3001h:0B") == {"3001", "3001:0B"}
    by_name = shown("控制模式")
    assert {"3001", "3001:0B", "303D", "303D:0B"} <= by_name and "3001:0C" not in by_name
    assert shown("01-11") >= {"3001:0B", "303D:0B"}
    assert shown("60") >= {"6040", "6041", "60FF"} and "1600" not in shown("60")
    assert shown("no such thing") == set()


def test_value_text_shows_decimal_and_hex():
    def entry(data_type):
        return eds.OdEntry(0x2000, 0, "x", data_type, "ro")

    assert od_page.value_text(entry(0x0006), b"\xe8\x03") == "1000 (0x03E8)"
    assert od_page.value_text(entry(0x0003), b"\xfb\xff") == "-5 (0xFFFB)"
    assert od_page.value_text(entry(0x0007), b"\x92\x01\x02\x00") == "131474 (0x00020192)"
    assert od_page.value_text(entry(0x0005), b"\x07") == "7 (0x07)"
    assert od_page.value_text(entry(0x0009), b"01-OMS2C-N015RE") == "01-OMS2C-N015RE"
    assert od_page.value_text(entry(0x0005), b"\x07\x01") == "07 01"
    abort = SdoAbortError(6, 0x3001, 0, 0x06020000, "Object does not exist in the object dictionary.")
    assert (
        od_page.value_text(entry(0x0005), abort)
        == "06020000h Object does not exist in the object dictionary."
    )


# --------------------------------------------------------------------------- the window
def _od_menu(app):
    bar = app.nametowidget(app["menu"])
    view = app.nametowidget(bar.entrycget(1, "menu"))
    index = next(i for i in range(view.index("end") + 1) if view.type(i) == "checkbutton")
    return view, index


def _show(app):
    """Tick 檢視 → OD and bring the tab to the front (the 參數 and 診斷 pages poll only while shown)."""
    view, index = _od_menu(app)
    if not app.od_var.get():
        view.invoke(index)
    od = app.pages["od"]
    app.notebook.select(od)
    app.update()
    return od


def _settle(app) -> int:
    """Wait until the other pages finished what they queued at connect; returns the number of frames sent.
    The 監視資料 page reads 3046h twice a second on any tab: its own Hold box stops that."""
    app.pages["monitor"].hold.set(True)
    sent = app.controller.transport.sent
    count, since, end = len(sent), time.monotonic(), time.monotonic() + 20
    while time.monotonic() < end:
        app.update()
        time.sleep(0.01)
        if len(sent) != count:
            count, since = len(sent), time.monotonic()
        elif time.monotonic() - since > 0.6 and not app.worker.busy():
            return count
    raise AssertionError("the bus never went quiet")


def _sdo(app, start: int = 0) -> list[tuple[str, int, int]]:
    """("up" | "down", index, sub) of every SDO initiate request the mock received since frame `start`."""
    out = []
    for f in app.controller.transport.sent[start:]:
        if f.can_id == 0x600 + app.motor.node and f.data[0] >> 5 in (1, 2):
            out.append(("down" if f.data[0] >> 5 == 1 else "up", f.data[1] | f.data[2] << 8, f.data[3]))
    return out


def _expand(od, iid):
    od.tree.item(iid, open=True)
    od.tree.focus(iid)
    od.tree.event_generate("<<TreeviewOpen>>")
    od.update()


def _double_click(app, od, iid):
    if od.tree.selection() != (iid,):  # the first click of the pair selects the row
        od.tree.selection_set(iid)
    od.tree.focus(iid)
    app.update()
    od._edit()  # what <Double-1> on the row calls
    app.update()


def _keypad(app):
    """The keypad a double-click on a parameter opens once the row's value has been read again."""
    _until(app, lambda: _keypads(app))
    [keypad] = _keypads(app)
    return keypad


def _keypads(app):
    from dexmart_hmi.pages import CalcDialog

    return [w for w in app.winfo_children() if isinstance(w, CalcDialog) and w.winfo_exists()]


@pytest.fixture
def boxes(monkeypatch):
    shown = []
    for box in ("showwarning", "showinfo", "showerror"):
        monkeypatch.setattr(f"tkinter.messagebox.{box}", lambda *a, _b=box, **k: shown.append((_b, *a)))
    return shown


def test_the_tab_is_off_until_the_view_menu_shows_it_after_diagnosis(app):
    from dexmart_hmi import theme

    od = app.pages["od"]
    view, index = _od_menu(app)
    assert view.entrycget(index, "label") == OD_LABEL
    assert app.notebook.tab(od, "state") == "hidden" and not app.od_var.get()
    view.invoke(index)
    assert app.notebook.tab(od, "state") == "normal" and app.notebook.tab(od, "text") == OD_LABEL
    assert app.notebook.index(od) == app.notebook.index(app.pages["diag"]) + 1
    assert theme.load_settings()["connection"]["od"] is True
    view.invoke(index)
    assert app.notebook.tab(od, "state") == "hidden"
    assert theme.load_settings()["connection"]["od"] is False


def test_the_saved_choice_comes_back_at_the_next_start():
    from dexmart_hmi.__main__ import merge_settings

    defaults = {"backend": "mock", "channel": "can0", "nodes": "6"}
    assert merge_settings(defaults, {"connection": {"od": True}}, {})["od"] is True
    assert merge_settings(defaults, {"connection": {"od": False}}, {})["od"] is False
    for junk in ("yes", 1, None, [True]):
        assert "od" not in merge_settings(defaults, {"connection": {"od": junk}}, {})
    saved = {"connection": {"offline_eds": "OMS2MD1 V0100"}}
    assert merge_settings(defaults, saved, {})["offline_eds"] == "OMS2MD1 V0100"


@pytest.fixture
def od_saved(monkeypatch):
    """Listed before `app`: the App starts with the saved setting on."""
    from dexmart_hmi import app as app_mod

    monkeypatch.setattr(app_mod, "UART_DEFAULTS", {**app_mod.UART_DEFAULTS, "od": True})


def test_a_start_with_the_setting_on_shows_the_tab(od_saved, app):
    assert app.od_var.get() and app.notebook.tab(app.pages["od"], "state") == "normal"
    assert app.notebook.index(app.pages["od"]) == 3


def test_offline_the_tree_shows_the_picked_dictionary_without_values(app):
    od = _show(app)
    labels = list(od.eds_box.cget("values"))
    assert "OMS2MD1 V0100" in labels and len(labels) == 8  # one per firmware, the two variants as one
    assert str(od.eds_box.cget("state")) == "readonly"
    od.eds_box.set("OMS2MD1 V0100")
    od.eds_box.event_generate("<<ComboboxSelected>>")
    app.update()
    tops = od.tree.get_children()
    assert len(tops) == 156 and tops[0] == "1000" and list(tops) == sorted(tops)
    assert len(od.tree.get_children("3001")) == 33 and not od.tree.item("3001", "open")
    assert od.tree.item("3001", "text") == "3001h" and od.tree.item("3001:0B", "text") == "3001h:0B"
    assert od.tree.set("3001:0B", "name") == "01-11  M1: 控制模式"
    assert (
        od.tree.set("3001:0B", "type") == "UNSIGNED16"
        and od.tree.set("3001:0B", "access") == "讀寫（可對應 RPDO）"
    )
    assert od.tree.set("6040", "name") == "Controlword" and od.tree.set("6040", "value") == ""
    _expand(od, "3001")  # nothing to read from
    od.reread.invoke()
    _pump(app, 0.3)
    assert od.tree.set("3001:0B", "value") == ""
    od.eds_box.set("M01VDU1 V0300")
    od.eds_box.event_generate("<<ComboboxSelected>>")
    app.update()
    assert len(od.tree.get_children()) == 85
    assert app.settings["offline_eds"] == "M01VDU1 V0300"


def test_connected_the_tree_is_the_drives_dictionary_and_expanding_reads_only_that_object(app):
    od = _show(app)
    _connect(app)
    assert od.eds_box.get() == "OMS2MD1 V0100" and str(od.eds_box.cget("state")) == "disabled"
    assert len(od.tree.get_children()) == 156
    drive = _drive(app)
    drive.eep[(1, 11)] = 6
    drive.eep[(1, 2)] = 1000
    start = _settle(app)
    assert od.tree.set("3001:0B", "value") == ""  # nothing is read before the row is opened
    _expand(od, "3001")
    _until(app, lambda: od.tree.set("3001:20", "value") != "")
    assert (
        od.tree.set("3001:0B", "value") == "6 (0x0006)" and od.tree.set("3001:02", "value") == "1000 (0x03E8)"
    )
    requests = _sdo(app, start)
    assert requests == [("up", 0x3001, sub) for sub in range(33)]
    # the mock has no sub-index 0 there: its abort is the cell's text, not a box
    assert od.tree.set("3001:00", "value").startswith("06020000h Object does not exist")
    assert od.tree.set("3002:01", "value") == ""


def test_reread_reads_the_open_objects_and_the_single_values_again(app):
    od = _show(app)
    _connect(app)
    drive = _drive(app)
    _expand(od, "303D")
    _until(app, lambda: od.tree.set("303D:20", "value") != "")
    drive.ram[(1, 2)] = 77
    drive.od[(0x6041, 0)] = 0x0250
    start = _settle(app)
    od.reread.invoke()
    _until(app, lambda: od.tree.set("303D:02", "value") == "77 (0x004D)")
    _until(app, lambda: od.tree.set("6041", "value") == "592 (0x0250)")
    _settle(app)
    requests = _sdo(app, start)
    d = _dictionary()
    single = {i for i, o in d.objects.items() if o.is_var and o.entries[0].readable}
    assert {r[0] for r in requests} == {"up"}
    assert {index for _kind, index, _sub in requests} == single | {0x303D}
    assert 0x300A not in single  # write only: never read


def test_a_selected_single_value_is_read_and_a_write_only_object_never_is(app):
    od = _show(app)
    _connect(app)
    _drive(app).od[(0x6041, 0)] = 0x0640
    start = _settle(app)
    od.tree.selection_set("6041")
    _until(app, lambda: od.tree.set("6041", "value") == "1600 (0x0640)")
    od.tree.selection_set("300A")
    _expand(od, "3051")  # Multi-Drive: sub-index 0 is read, the three command sub-indexes are write only
    _until(app, lambda: od.tree.set("3051:00", "value") != "")
    _settle(app)
    assert _sdo(app, start) == [("up", 0x6041, 0), ("up", 0x3051, 0)]
    assert od.tree.set("300A", "value") == "" and od.tree.set("3051:01", "value") == ""


def test_a_silent_drive_costs_one_timeout_not_one_per_sub_index(app):
    od = _show(app)
    _connect(app)
    start = _settle(app)
    _drive(app).nmt_state = 0x04  # stopped: no SDO answer
    _expand(od, "3001")
    _until(app, lambda: app.status_label.cget("text").startswith("連線逾時"), 15)
    _settle(app)
    assert _sdo(app, start) == [("up", 0x3001, 0)] * 3  # one read with its two retries
    assert od.tree.set("3001:01", "value") == ""
    _drive(app).nmt_state = 0x7F
    od.reread.invoke()
    _until(app, lambda: od.tree.set("3001:01", "value") != "")


def test_search_box_filters_the_tree_and_keeps_what_was_read(app):
    od = _show(app)
    _connect(app)
    _expand(od, "3001")
    _until(app, lambda: od.tree.set("3001:20", "value") != "")
    before = od.tree.set("3001:0B", "value")
    od.search.set("6040")
    app.update()
    assert od.tree.get_children() == ("6040",)
    od.search.set("3001:0b")
    app.update()
    assert od.tree.get_children() == ("3001",) and od.tree.get_children("3001") == ("3001:0B",)
    od.search.set("")
    app.update()
    assert len(od.tree.get_children()) == 156 and len(od.tree.get_children("3001")) == 33
    assert od.tree.get_children("3001")[0x0B] == "3001:0B" and od.tree.set("3001:0B", "value") == before


def test_double_click_on_a_ram_parameter_opens_the_keypad_on_ram_and_writes_through_it(app, boxes):
    od = _show(app)
    _connect(app)
    drive = _drive(app)
    drive.ram[(9, 17)] = 1
    _expand(od, "3045")
    _until(app, lambda: od.tree.set("3045:11", "value") == "1 (0x0001)")
    start = _settle(app)
    _double_click(app, od, "3045:11")
    keypad = _keypad(app)
    assert keypad.pid == "09-17" and keypad.target.get() == "ram" and keypad.display.get() == "1"
    keypad._key("2")
    keypad._ok()
    _until(app, lambda: drive.ram[(9, 17)] == 2, 30)
    _until(app, lambda: od.tree.set("3045:11", "value") == "2 (0x0002)")
    assert drive.eep[(9, 17)] == 0
    assert boxes == [("showinfo", "提示資訊", "09-17 已寫入 2\n請按 C (Configure) 生效")]
    downloads = [r for r in _sdo(app, start) if r[0] == "down"]
    assert downloads == [("down", 0x3045, 0x11)]
    assert app.pages["params"].values["ram"]["09-17"] == 2


def test_double_click_on_an_eep_parameter_asks_before_writing(app, boxes, monkeypatch):
    asked = []
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda *a, **k: asked.append(a) or False)
    od = _show(app)
    _connect(app)
    _expand(od, "3009")
    _until(app, lambda: od.tree.set("3009:11", "value") != "")
    start = _settle(app)
    _double_click(app, od, "3009:11")
    keypad = _keypad(app)
    assert keypad.target.get() == "eep"
    keypad._key("3")
    keypad._ok()  # answered no
    _pump(app, 0.5)
    assert len(asked) == 1 and "EEP" in asked[0][1] and "Node 6" in asked[0][1]
    assert [r for r in _sdo(app, start) if r[0] == "down"] == [] and _drive(app).eep[(9, 17)] == 0
    keypad.destroy()


def test_a_value_outside_the_file_range_is_refused_and_nothing_is_sent(app, boxes):
    od = _show(app)
    _connect(app)
    start = _settle(app)
    _expand(od, "3045")
    _until(app, lambda: od.tree.set("3045:11", "value") != "")
    _double_click(app, od, "3045:11")
    keypad = _keypad(app)
    high = app.motor.catalog["09-17"].raw_max + 1
    keypad.display.set(str(high))
    keypad._ok()
    _pump(app, 0.5)
    assert [b[0] for b in boxes] == ["showerror"] and "09-17" in boxes[0][2]
    assert [r for r in _sdo(app, start) if r[0] == "down"] == []
    keypad.destroy()


@pytest.mark.parametrize(
    "iid",
    [
        "6040",
        "6060",
        "60FF",
        "607A",
        "6071",
        "300A",
        "3014",
        "1017",
        "1600:01",
        "3051:01",
        "300B:01",
        "3001:00",
    ],
)
def test_double_click_on_anything_but_a_parameter_sends_nothing(app, boxes, iid):
    od = _show(app)
    _connect(app)
    if ":" in iid:
        _expand(od, iid[:4])
    od.tree.selection_set(iid)
    start = _settle(app)
    app._note_until = 0.0
    _double_click(app, od, iid)
    _pump(app, 0.5)
    assert _sdo(app, start) == [] and len(app.controller.transport.sent) == start
    assert not _keypads(app) and not boxes
    assert od.tree.item(iid, "text") in app.status_label.cget("text")
    assert _drive(app).controlwords == [] and _drive(app).maintenance == []


def test_the_whole_tab_never_sends_a_download_by_itself(app, boxes, monkeypatch):
    """Open every object, read everything again, double-click rows of every kind: uploads only."""
    od = _show(app)
    _connect(app)
    start = _settle(app)
    monkeypatch.setattr(
        app, "mit_active", lambda: True
    )  # the keypad refuses: only the tab's own frames remain
    for iid in od.tree.get_children():
        if od.tree.get_children(iid):
            _expand(od, iid)
    od.reread.invoke()
    for iid in ("6040", "3001:0B", "300A", "1017", "3051:01"):
        _double_click(app, od, iid)
    _until(app, lambda: od.tree.set("60FF", "value") != "", 60)
    _settle(app)
    requests = _sdo(app, start)
    assert len(requests) > 1800 and {r[0] for r in requests} == {"up"}
    assert not _keypads(app) and not boxes


def test_double_click_while_mit_streams_refuses_in_the_status_bar(app, boxes, monkeypatch):
    od = _show(app)
    _connect(app)
    _expand(od, "3045")
    monkeypatch.setattr(app, "mit_active", lambda: True)
    for iid, said in (("3045:11", "MIT"), ("6040", "6040h")):
        app._note_until = 0.0
        _double_click(app, od, iid)
        _pump(app, 0.5)  # a keypad would come after the row's read
        assert not _keypads(app) and not boxes and said in app.status_label.cget("text")


def test_a_locked_parameter_keeps_the_eds_name_and_asks_for_the_level(app, boxes):
    od = _show(app)
    _connect(app)
    assert app.access_level == 0 and app.locked(app.motor.catalog["01-01"])
    assert od.tree.set("3001:01", "name") == "M1: Motor-Sensor Type"
    _expand(od, "3001")
    _double_click(app, od, "3001:01")
    assert not _keypads(app) and [b[0] for b in boxes] == ["showwarning"]
    app.set_access_level(3)
    app.update()
    assert od.tree.set("3001:01", "name").startswith("01-01  ")
    assert od.tree.set("3001:01", "name") != "01-01  M1: Motor-Sensor Type"


def test_a_uart_link_has_no_od(app, boxes):
    od = _show(app)
    view, index = _od_menu(app)
    app.settings.update(backend="mock-uart", channel="mock", nodes="9", rs485=False, slave=200)
    _connect(app)
    assert not app.controller.can_frames
    assert app.notebook.tab(od, "state") == "hidden" and str(view.entrycget(index, "state")) == "disabled"
    assert app.od_var.get()
    app.disconnect()
    _until(app, lambda: app.controller is None)
    assert app.notebook.tab(od, "state") == "normal" and str(view.entrycget(index, "state")) == "normal"


def test_a_drive_version_without_an_eds_shows_the_same_model_s_nearest_file(app, boxes, monkeypatch):
    """The bench PJI106 of 2026-11-27 reports V0101; only V0100 EDS files exist. Writes still need the
    drive's own V0101 parameter file."""
    from dexmart import MockDrive
    from dexmart_hmi import app as app_mod

    v101 = "OMS2MD1V101b 2026112010T2"
    monkeypatch.setattr(app_mod, "_mock_drives", lambda nodes: [MockDrive(6, firmware_version=v101)])
    od = _show(app)
    _connect(app)
    assert app.motor.identity.firmware_version == v101 and (
        app.motor.driver.model,
        app.motor.driver.fw,
        app.motor.driver.version,
    ) == ("OMS2", "MD1", 101)
    assert od.eds_box.get() == "OMS2MD1 V0100" and len(od.tree.get_children()) == 156
    assert od.file_text.cget("text") == "OMS2MD1_V0100_20260506_R10_CIA402CAN.eds（內建）"
    _expand(od, "3001")
    assert od.tree.set("3001:1D", "name").startswith("01-29  ")  # a V0101 parameter, named by its file
    assert od.tree.set("3001:12", "name") == "Reserved"  # 01-18: reserved in V0101, rww in the EDS
    assert "link" not in od.tree.item("3001:12", "tags") and "link" in od.tree.item("3001:1D", "tags")
    start = _settle(app)
    _double_click(app, od, "6040")
    _pump(app, 0.5)
    assert not _keypads(app) and not boxes and "6040h" in app.status_label.cget("text")
    assert {r[0] for r in _sdo(app, start)} <= {"up"} and _drive(app).controlwords == []


def test_a_firmware_without_an_eds_says_only_that(app, monkeypatch):
    from dexmart import MockDrive
    from dexmart_hmi import app as app_mod

    other = "OMS3MD1V100 2026111110T11"  # no EDS of this model at all
    monkeypatch.setattr(app_mod, "_mock_drives", lambda nodes: [MockDrive(6, firmware_version=other)])
    od = _show(app)
    _connect(app)
    assert od.eds_box.get() == "" and od.tree.get_children() == ("no-eds",)
    assert od.tree.set("no-eds", "name") == "此型號沒有 EDS 檔"
    start = _settle(app)
    od.reread.invoke()
    _double_click(app, od, "no-eds")
    _pump(app, 0.3)
    assert _sdo(app, start) == []


def test_language_switch_keeps_the_tab_and_translates_names(app):
    od = _show(app)
    _connect(app)
    app.set_language("en")
    _pump(app, 2.0)
    od = app.pages["od"]
    english = "CANopen OD (Object Dictionary)"
    assert app.notebook.tab(od, "state") == "normal" and app.notebook.tab(od, "text") == english
    view, index = _od_menu(app)
    assert view.entrycget(index, "label") == english
    assert od.tree.heading("name", "text") == "Name" and od.reread.cget("text") == "Read again"
    name = od.tree.set("3001:0B", "name")
    assert name.startswith("01-11  ") and name.isascii() and "Control Mode" in name
    app.set_language("zh_TW")
    _pump(app, 2.0)
    assert app.pages["od"].tree.set("3001:0B", "name") == "01-11  M1: 控制模式"


def test_an_external_eds_that_cannot_be_read_says_so_and_breaks_no_other_window(app, monkeypatch, tmp_path):
    from importlib.resources import files

    name = "OMS2MD1_V0100_20260506_R10_CIA402CAN.eds"
    text = files("dexmart").joinpath("data", "eds", name).read_text(encoding="utf-8-sig")
    (tmp_path / name).write_text(text, encoding="utf-16")  # saved as "Unicode" in a text editor
    monkeypatch.setattr(eds, "EXTERNAL_DIR", tmp_path)
    od = _show(app)
    od.eds_box.set("OMS2MD1 V0100")
    od.eds_box.event_generate("<<ComboboxSelected>>")
    app.update()
    assert od.tree.get_children() == ("no-eds",) and od.tree.set("no-eds", "name") == "EDS 檔無法讀取"
    _connect(app)
    assert od.tree.get_children() == ("no-eds",) and od.tree.set("no-eds", "name") == "EDS 檔無法讀取"
    assert app.cia402.page.motor is app.motor and app.netio.page.motor is app.motor  # listeners after the tab
    od.reread.invoke()
    app.disconnect()
    _until(app, lambda: app.controller is None)
    assert od.tree.get_children() == ("no-eds",)


def test_the_keypad_starts_from_the_value_the_drive_has_now(app, boxes):
    od = _show(app)
    _connect(app)
    drive = _drive(app)
    drive.ram[(9, 17)] = 1
    _expand(od, "3045")
    _until(app, lambda: od.tree.set("3045:11", "value") == "1 (0x0001)")
    drive.ram[(9, 17)] = 2  # changed since the tab read it (another window, another master)
    _settle(app)
    _double_click(app, od, "3045:11")
    keypad = _keypad(app)
    assert keypad.display.get() == "2" and od.tree.set("3045:11", "value") == "2 (0x0002)"
    assert app.pages["params"].values["ram"]["09-17"] == 2
    keypad.destroy()


def test_a_double_click_during_a_long_read_still_reads_the_row_again(app, boxes, monkeypatch):
    import threading

    od = _show(app)
    _connect(app)
    drive = _drive(app)
    drive.ram[(9, 17)] = 1
    _settle(app)
    past_the_row, clicked = threading.Event(), threading.Event()
    read = app.motor.read_object

    def slow(index, sub):
        if (index, sub) == (0x3045, 0x12) and not past_the_row.is_set():
            drive.ram[(9, 17)] = 2  # changed after this job read 3045h:11
            past_the_row.set()
            clicked.wait(5)
        return read(index, sub)

    monkeypatch.setattr(app.motor, "read_object", slow)
    _expand(od, "3045")
    _until(app, past_the_row.is_set)
    _double_click(app, od, "3045:11")
    clicked.set()
    keypad = _keypad(app)
    assert keypad.display.get() == "2" and app.pages["params"].values["ram"]["09-17"] == 2
    keypad.destroy()


def test_rows_asked_for_after_an_axis_switch_are_read_when_the_old_axis_job_ends(multi, boxes):
    app = multi
    od = _show(app)
    _settle(app)
    app.controller.transport.drives[6].nmt_state = 0x04  # node 6 stops answering
    _expand(od, "3045")  # a job that waits for node 6's timeout
    app.select_axis(7)
    _until(app, lambda: app.motor.node == 7)
    _expand(od, "3045")
    _double_click(app, od, "3045:11")
    _until(app, lambda: _keypads(app), 20)
    [keypad] = _keypads(app)
    assert keypad.motor.node == 7 and keypad.display.get() == "0"
    assert od.tree.set("3045:01", "value") == "0 (0x0000)" and od.tree.set("3045:11", "value") == "0 (0x0000)"
    keypad.destroy()
    od.tree.selection_set("3045:02")
    _pump(app, 0.5)
    assert not _keypads(app)


def _hold_read(app, monkeypatch, where, *, node_busy: bool = False):
    import threading

    reached, release = threading.Event(), threading.Event()
    read = app.motor.read_object

    def slow(index, sub):
        if (index, sub) == where and not reached.is_set():
            with app.motor._sdo._lock if node_busy else contextlib.nullcontext():
                reached.set()
                release.wait(5)
                return read(index, sub)
        return read(index, sub)

    monkeypatch.setattr(app.motor, "read_object", slow)
    return reached, release


def _uploads_of_3045_after(app, monkeypatch, od, end):
    """Open 3045h, call `end()` while the job is at sub-index 3, and list what the job still read."""
    reached, release = _hold_read(app, monkeypatch, (0x3045, 0x03))
    _expand(od, "3045")
    _until(app, reached.is_set)
    start = len(app.controller.transport.sent)
    end()
    release.set()
    _pump(app, 1.0)
    return [r for r in _sdo(app, start) if r[:2] == ("up", 0x3045)]


def test_an_emergency_stop_ends_the_read_that_is_running(app, boxes, monkeypatch):
    od = _show(app)
    _connect(app)
    _settle(app)
    assert _uploads_of_3045_after(app, monkeypatch, od, app.emergency_stop) == [("up", 0x3045, 3)]


def test_hiding_the_tab_ends_the_read_that_is_running(app, boxes, monkeypatch):
    od = _show(app)
    _connect(app)
    _settle(app)
    view, index = _od_menu(app)
    assert _uploads_of_3045_after(app, monkeypatch, od, lambda: view.invoke(index)) == [("up", 0x3045, 3)]


def test_another_tab_ends_the_read_that_is_running_and_queues_nothing(app, boxes, monkeypatch):
    """Codex 2026-12-04: the job read the rest of its rows after a tab switch and queued the unread ones."""
    od = _show(app)
    _connect(app)
    _settle(app)
    start = len(app.controller.transport.sent)

    def show_a_tab_that_reads_no_3045h():
        app.notebook.select(app.pages["monitor"])
        app.update()

    assert _uploads_of_3045_after(app, monkeypatch, od, show_a_tab_that_reads_no_3045h) == [("up", 0x3045, 3)]
    app.notebook.select(od)
    _pump(app, 1.0)
    assert [r for r in _sdo(app, start) if r[:2] == ("up", 0x3045)] == [("up", 0x3045, s) for s in range(4)]


def test_a_stop_on_the_stop_thread_goes_out_before_the_rows_still_to_read(multi, monkeypatch):
    app = multi
    _quiet(monkeypatch, app)
    od = _show(app)
    page, drive = _net_io(app, {(9, 1): 1}, x=1)  # X0 = FWD, on in the drive
    tables = ("3001", "3002", "3003")
    for iid in tables:
        od.tree.item(iid, open=True)
    _settle(app)
    reached, release = _hold_read(app, monkeypatch, (0x3001, 0x03), node_busy=True)
    od.reread.invoke()
    _until(app, reached.is_set)
    start = len(app.controller.transport.sent)
    page.all_off()
    release.set()
    _until(app, lambda: drive.od[(0x3014, 0)] == 0)
    _settle(app)
    requests = _sdo(app, start)
    # 3045h is closed in the tree: those uploads are the stop job's own check of RAM 09-01..16
    ahead = [r for r in requests[: requests.index(("down", 0x3014, 0))] if r[1] != 0x3045]
    assert ahead == [("up", 0x3001, 3)]  # the read that was on its way, and no other
    rows = [iid for table in tables for iid in od.tree.get_children(table)]
    read = [f"{index:04X}:{sub:02X}" for _up, index, sub in requests if f"{index:04X}" in tables]
    assert read == rows[rows.index("3001:03") :]  # the rows left are read afterwards, each once
    assert all(od.tree.set(iid, "value") for iid in rows)


def test_rows_wait_for_a_long_stop_without_spinning_the_worker_and_tk_keeps_running(app, boxes, monkeypatch):
    import threading

    od = _show(app)
    _connect(app)
    _settle(app)
    stop_ends = threading.Event()
    stop = threading.Thread(target=lambda: stop_ends.wait(5), daemon=True)
    stop.start()
    app.stop_threads = (*app.stop_threads, stop)
    timer = threading.Timer(1.5, stop_ends.set)
    timer.start()
    submitted = []
    submit = app.worker.submit
    monkeypatch.setattr(app.worker, "submit", lambda *a, **k: (submitted.append(a[0]), submit(*a, **k))[1])
    fired = []
    try:
        _expand(od, "1018")
        app.after(300, lambda: fired.append(stop.is_alive()))
        _until(app, lambda: fired, timeout=1.2)
        assert fired == [True] and not submitted
    finally:
        stop_ends.set()
        timer.cancel()
    _until(app, lambda: all(od.tree.set(iid, "value") for iid in od.tree.get_children("1018")))


def test_a_rebuilt_tab_leaves_no_pending_retry_of_the_old_page(app, boxes):
    import threading

    od = _show(app)
    _connect(app)
    _settle(app)
    stop_ends = threading.Event()
    stop = threading.Thread(target=lambda: stop_ends.wait(5), daemon=True)
    stop.start()
    app.stop_threads = (*app.stop_threads, stop)
    try:
        _expand(od, "1018")
        retry = od._retry
        assert retry is not None
        app.set_language("en")
        app.update_idletasks()
        assert not od.winfo_exists() and retry not in app.tk.splitlist(app.tk.call("after", "info"))
    finally:
        stop_ends.set()
        app.set_language("zh_TW")
        app.update()


def test_a_worker_queue_that_is_never_empty_does_not_starve_the_tab(app, boxes):
    import threading

    od = _show(app)
    _connect(app)
    _settle(app)
    over = threading.Event()

    def other():  # jobs that queue as fast as they end
        time.sleep(0.005)
        if not over.is_set():
            app.worker.submit(other)

    app.worker.submit(other)
    _expand(od, "1018")
    try:
        _until(app, lambda: all(od.tree.set(iid, "value") for iid in od.tree.get_children("1018")))
    finally:
        over.set()


def test_a_double_click_still_opens_the_keypad_when_the_read_made_room_for_another_job(
    app, boxes, monkeypatch
):
    od = _show(app)
    _connect(app)
    drive = _drive(app)
    drive.ram[(9, 17)] = 1
    _settle(app)
    reached, release = _hold_read(app, monkeypatch, (0x3045, 0x03))
    _expand(od, "3045")
    _until(app, reached.is_set)
    _double_click(app, od, "3045:11")  # a row the running job has not come to
    drive.ram[(9, 17)] = 2
    app.worker.submit(lambda: None)
    release.set()
    keypad = _keypad(app)
    assert keypad.display.get() == "2" and od.tree.set("3045:11", "value") == "2 (0x0002)"
    _settle(app)
    assert len(_keypads(app)) == 1 and od.tree.set("3045:20", "value") != ""
    keypad.destroy()


def test_a_read_from_before_the_tree_was_rebuilt_is_not_shown_in_the_new_tree(multi, monkeypatch):
    app = multi
    od = _show(app)
    _settle(app)
    first = app.motor
    reached, release = _hold_read(app, monkeypatch, (0x3045, 0x03))
    _expand(od, "3045")
    _until(app, reached.is_set)
    app.select_axis(7)
    app.select_axis(6)
    assert app.motor is first and od.tree.set("3045:01", "value") == ""
    start = len(app.controller.transport.sent)
    release.set()
    _pump(app, 1.0)
    assert od.tree.set("3045:01", "value") == "" and not od.tree.item("3045", "open")
    assert [r for r in _sdo(app, start) if r[:2] == ("up", 0x3045)] == [("up", 0x3045, 3)]
    _expand(od, "3045")
    _until(app, lambda: od.tree.set("3045:20", "value") != "")


@pytest.mark.parametrize("leave", ["another row", "another tab"])
def test_no_keypad_opens_after_the_user_went_on_to_something_else(app, boxes, monkeypatch, leave):
    od = _show(app)
    _connect(app)
    _expand(od, "3045")
    _settle(app)
    reached, release = _hold_read(app, monkeypatch, (0x3045, 0x11))
    _double_click(app, od, "3045:11")
    _until(app, reached.is_set)
    if leave == "another row":
        od.tree.selection_set("3045:12")
    else:
        app.notebook.select(app.pages["params"])
    app.update()
    release.set()
    _settle(app)
    assert not _keypads(app)
    app.notebook.select(od)
    od.tree.selection_set("3045:11")
    _pump(app, 0.5)
    assert not _keypads(app)


def test_no_keypad_opens_after_an_emergency_stop(app, boxes, monkeypatch):
    od = _show(app)
    _connect(app)
    _expand(od, "3045")
    _settle(app)
    _drive(app).ram[(9, 17)] = 3
    reached, release = _hold_read(app, monkeypatch, (0x3045, 0x11))
    _double_click(app, od, "3045:11")
    _until(app, reached.is_set)
    app.emergency_stop()
    release.set()  # the drive still answers the read that was on its way
    _settle(app)
    assert od.tree.selection() == ("3045:11",) and od.tree.set("3045:11", "value") == "3 (0x0003)"
    assert not _keypads(app)
    _double_click(app, od, "3045:11")
    _keypad(app).destroy()


def test_a_parameter_is_unsigned_16_bits_whatever_type_an_external_eds_gives_it(
    app, boxes, monkeypatch, tmp_path
):
    from importlib.resources import files

    name = "OMS2MD1_V0100_20260506_R10_CIA402CAN.eds"
    head, section = files("dexmart").joinpath("data", "eds", name).read_text("utf-8-sig").split("[3045sub11]")
    assert "DataType=0x0006" in section.split("[")[0]
    section = section.replace("DataType=0x0006", "DataType=0x0003", 1)  # INTEGER16
    (tmp_path / name).write_text(f"{head}[3045sub11]{section}", encoding="utf-8")
    monkeypatch.setattr(eds, "EXTERNAL_DIR", tmp_path)
    od = _show(app)
    _connect(app)
    _drive(app).ram[(9, 17)] = 40000
    _expand(od, "3045")
    _settle(app)
    _double_click(app, od, "3045:11")
    keypad = _keypad(app)
    assert keypad.display.get() == "40000" and app.pages["params"].values["ram"]["09-17"] == 40000
    keypad.destroy()


def test_a_parameter_the_drive_s_new_parameter_file_lacks_opens_no_keypad(app, boxes, monkeypatch):
    od = _show(app)
    _connect(app)
    _expand(od, "3045")
    _settle(app)
    reached, release = _hold_read(app, monkeypatch, (0x3045, 0x11))
    _double_click(app, od, "3045:11")
    _until(app, reached.is_set)
    app.motor.use_driver_file(("B01", "VDU2", 401))  # as a worker job would, before the pages hear of it
    assert "09-17" not in app.motor.catalog
    release.set()
    _settle(app)
    assert not _keypads(app) and not boxes
    od.tree.selection_set("3045:12")
    _until(app, lambda: od.tree.set("3045:12", "value") != "")


def test_a_real_double_click_on_a_row_reaches_the_tab(app, boxes):
    od = _show(app)
    _connect(app)
    _settle(app)
    od.tree.see("6040")
    app.update()
    x, y, _w, h = od.tree.bbox("6040", "name")
    app._note_until = 0.0
    for _press in range(2):  # Tk makes <Double-1> of two presses at one place
        od.tree.event_generate("<ButtonPress-1>", x=x + 8, y=y + h // 2)
        od.tree.event_generate("<ButtonRelease-1>", x=x + 8, y=y + h // 2)
    app.update()
    assert "6040h" in app.status_label.cget("text") and not _keypads(app) and not boxes


def test_a_write_that_lands_after_an_axis_switch_is_not_shown_on_the_new_axis(multi, monkeypatch):
    app = multi
    od = _show(app)
    heard = {}
    monkeypatch.setattr(app.pages["params"], "edit", lambda pid, **kw: heard.update(kw, pid=pid))
    _expand(od, "3045")
    _until(app, lambda: od.tree.set("3045:11", "value") != "")
    _double_click(app, od, "3045:11")
    _until(app, lambda: "then" in heard)
    app.select_axis(7)
    _until(app, lambda: app.motor.node == 7)
    _expand(od, "3045")
    _until(app, lambda: od.tree.set("3045:11", "value") == "0 (0x0000)")
    heard["then"](heard["pid"], "ram", 2)  # node 6's keypad wrote 2 and read it back
    assert od.tree.set("3045:11", "value") == "0 (0x0000)"


def test_many_clicks_on_a_silent_drive_cost_one_timeout(app):
    od = _show(app)
    _connect(app)
    start = _settle(app)
    _drive(app).nmt_state = 0x04  # stopped: no SDO answer
    singles = [i for i in od.tree.get_children() if not od.tree.get_children(i)][:8]
    for iid in singles:
        od.tree.selection_set(iid)
        app.update()
    _until(app, lambda: app.status_label.cget("text").startswith("連線逾時"), 15)
    _settle(app)
    assert _sdo(app, start) == [("up", int(singles[0], 16), 0)] * 3  # the first row and its two retries
    _drive(app).nmt_state = 0x7F
    od.tree.selection_set(singles[1])
    _until(app, lambda: od.tree.set(singles[1], "value") != "")


def test_no_download_from_start_to_disconnect_with_the_tab_on(od_saved, multi):
    """Connect, access level, axis switch and language rebuild with the tab shown: uploads only."""
    app = multi
    sent = app.controller.transport.sent
    od = app.pages["od"]
    app.notebook.select(od)
    _expand(od, "3001")
    _until(app, lambda: od.tree.set("3001:20", "value") != "")
    app.set_access_level(3)
    app.select_axis(7)
    _until(app, lambda: app.motor.node == 7)
    _expand(od, "303D")
    _until(app, lambda: od.tree.set("303D:20", "value") != "")
    app.set_language("en")
    _pump(app, 2.0)
    app.pages["od"].reread.invoke()
    _settle(app)
    app.disconnect()
    _until(app, lambda: app.controller is None)
    downloads = [f for f in sent if 0x600 < f.can_id < 0x680 and f.data[0] >> 5 == 1]
    assert downloads == [] and len(sent) > 100


def test_disconnect_clears_the_values_and_keeps_the_dictionary(app):
    od = _show(app)
    _connect(app)
    _expand(od, "3001")
    _until(app, lambda: od.tree.set("3001:20", "value") != "")
    app.disconnect()
    _until(app, lambda: app.controller is None)
    assert len(od.tree.get_children()) == 156 and od.tree.set("3001:20", "value") == ""
    assert str(od.eds_box.cget("state")) == "readonly" and od.eds_box.get() == "OMS2MD1 V0100"


# --------------------------------------------------------------------------- writing any object at level 3
def _object_dialogs(app):
    return [w for w in app.winfo_children() if isinstance(w, od_page.ObjectDialog) and w.winfo_exists()]


def _write_object(app, od, iid, text, monkeypatch, answer=True):
    """Double-click the row, type `text` in the dialog and press OK; returns the confirm texts asked."""
    asked = []
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda *a, **k: asked.append(a[1]) or answer)
    if ":" in iid:
        _expand(od, iid[:4])
    _double_click(app, od, iid)
    _until(app, lambda: _object_dialogs(app))
    [dialog] = _object_dialogs(app)
    dialog.value.set(text)
    dialog._ok()
    _pump(app, 0.3)
    return asked


def _refreshing(app, monkeypatch):
    monkeypatch.setattr(od_page, "REFRESH_MS", REFRESH_MS)
    od = _show(app)
    _connect(app)
    return od


def _reads_of(app, start, index):
    return [r for r in _sdo(app, start) if r[:2] == ("up", index)]


def test_the_rows_in_view_refresh_by_themselves_with_the_monitor_page_polling(app, monkeypatch):
    od = _refreshing(app, monkeypatch)
    assert not app.pages["monitor"].hold.get()
    drive = _drive(app)
    drive.od[(0x6041, 0)] = 0x0640
    od.tree.see("6041")
    _until(app, lambda: od.tree.set("6041", "value") == "1600 (0x0640)")
    assert od.tree.selection() == ()
    drive.od[(0x6041, 0)] = 0x0250
    _until(app, lambda: od.tree.set("6041", "value") == "592 (0x0250)")
    assert od.tree.set("3001:0B", "value") == ""
    assert not [r for r in _sdo(app) if r[0] == "down"]


def test_a_hidden_tab_or_a_disconnect_stops_the_refresh(app, monkeypatch):
    od = _refreshing(app, monkeypatch)
    od.tree.see("6041")
    _until(app, lambda: od.tree.set("6041", "value") != "")
    app.notebook.select(app.pages["params"])
    _pump(app, 0.3)
    start = len(app.controller.transport.sent)
    _pump(app, 1.5)
    assert _reads_of(app, start, 0x6041) == []
    app.notebook.select(od)
    _until(app, lambda: _reads_of(app, start, 0x6041))
    app.disconnect()
    _until(app, lambda: app.controller is None)
    assert od._tick_job is None


@pytest.mark.parametrize("every_row_fails", [True, False], ids=["every row fails", "the last row fails"])
def test_a_refresh_where_every_row_fails_backs_off_one_step_per_round(app, monkeypatch, every_row_fails):
    """Codex 2026-12-04: an abort on every row in view counted as a good read, so polling stayed at 500 ms.
    With other jobs queued a round runs as one job per row, so the round, not the job, decides."""
    od = _refreshing(app, monkeypatch)
    monkeypatch.setattr(app.worker, "busy", lambda: True)
    od.tree.see("6041")
    app.update()
    in_view = [od._rows[i].entry for i in od._listed() if od.tree.bbox(i) and od._rows[i].entry.readable]
    last = (in_view[-1].index, in_view[-1].sub)
    read, reads = app.motor.read_object, []

    def aborting(index, sub):
        if index == 0x6041:
            reads.append(time.monotonic())
        if every_row_fails or (index, sub) == last:
            raise SdoAbortError(6, index, sub, 0x06020000, "object does not exist")
        return read(index, sub)

    monkeypatch.setattr(app.motor, "read_object", aborting)
    _until(app, lambda: reads)
    _pump(app, 3.0)
    if every_row_fails:
        assert len(reads) == 3, reads  # 0.5 s, then 2 s: one step per round, not one per row
    else:
        assert len(reads) >= 5, reads


def test_a_refresh_leaves_the_value_typed_in_an_open_dialog(app, boxes, monkeypatch):
    od = _refreshing(app, monkeypatch)
    app.set_access_level(3)
    od.tree.see("1017")
    _double_click(app, od, "1017")
    _until(app, lambda: _object_dialogs(app))
    [dialog] = _object_dialogs(app)
    dialog.value.set("77")
    _drive(app).od[(0x1017, 0)] = 55
    _until(app, lambda: od.tree.set("1017", "value") == "55 (0x0037)")
    assert dialog.value.get() == "77"
    dialog.destroy()


def test_a_rebuilt_tab_leaves_no_pending_refresh_of_the_old_page(app, monkeypatch):
    od = _refreshing(app, monkeypatch)
    job = od._tick_job
    assert job is not None
    app.set_language("en")
    app.update_idletasks()
    try:
        assert not od.winfo_exists() and job not in app.tk.splitlist(app.tk.call("after", "info"))
    finally:
        app.set_language("zh_TW")
        app.update()


def test_a_pp_start_from_the_controlword_is_capped_at_the_drives_607fh(app, boxes, monkeypatch):
    """Chaim 2026-12-03: 6040h 0x1F in PP from the OD tab, the CiA 402 window never enabled."""
    od = _show(app)
    _connect(app)
    app.set_access_level(3)
    drive = _drive(app)
    drive.ram[(1, 11)] = 5
    drive.od[(0x6060, 0)] = drive.od[(0x6061, 0)] = 1
    drive.od[(0x6081, 0)] = 1000
    _settle(app)
    for word in ("0x06", "0x07", "0x0F", "0x1F"):
        _write_object(app, od, "6040", word, monkeypatch)
        _until(app, lambda: not app.worker.busy())
    _pump(app, 0.3)
    assert drive.controlwords[-1] == 0x0F
    assert any(T("沒有速度上限：驅動器的 607Fh（最大輪廓速度）是 0 或讀不到") in str(b) for b in boxes)
    drive.od[(0x607F, 0)] = 1000
    _write_object(app, od, "6040", "0x1F", monkeypatch)
    _until(app, lambda: drive.controlwords[-1] == 0x1F)


def test_the_access_column_says_what_the_access_type_means(app):
    od = _show(app)
    _connect(app)
    texts = {od.tree.set(iid, "access") for iid in ("6040", "6041", "300A")}
    assert texts == {"讀寫（可對應 RPDO）", "唯讀", "唯寫"}
    assert od_page.access_text("rwr") == "讀寫（可對應 TPDO）" and od_page.access_text("xyz") == "xyz"


def test_writable_objects_are_marked_only_at_access_level_3(app):
    od = _show(app)
    _connect(app)
    assert "link" not in od.tree.item("6040", "tags")
    app.set_access_level(3)
    assert "link" in od.tree.item("6040", "tags") and "link" in od.tree.item("1017", "tags")
    assert "link" not in od.tree.item("6041", "tags")  # read only
    app.set_access_level(0)
    assert "link" not in od.tree.item("6040", "tags")


def test_at_level_3_a_cia402_object_is_written_after_a_strong_warning_and_read_back(app, boxes, monkeypatch):
    od = _show(app)
    _connect(app)
    app.set_access_level(3)
    drive = _drive(app)
    drive.ram[(1, 11)] = 5
    start = _settle(app)
    asked = _write_object(app, od, "6060", "-1", monkeypatch)
    _until(app, lambda: od.tree.set("6060", "value") == "-1 (0xFF)")
    [text] = asked
    assert text.startswith("Node 6") and "6060h" in text and T("此物件可能讓馬達運轉或出力。") in text
    assert [r for r in _sdo(app, start) if r[0] == "down"] == [("down", 0x6060, 0)] and not boxes
    assert app.motor.cia402().enabled  # the emergency stop and close() now send disable voltage


def test_answering_no_writes_nothing_and_a_value_outside_the_type_is_refused(app, boxes, monkeypatch):
    od = _show(app)
    _connect(app)
    app.set_access_level(3)
    start = _settle(app)
    assert _write_object(app, od, "1017", "70000", monkeypatch) == []  # UNSIGNED16: refused before the ask
    assert [b[0] for b in boxes] == ["showerror"] and "65535" in boxes[0][2]
    for dialog in _object_dialogs(app):
        dialog.destroy()
    boxes.clear()
    assert len(_write_object(app, od, "1017", "0x20", monkeypatch, answer=False)) == 1
    _pump(app, 0.3)
    assert [r for r in _sdo(app, start) if r[0] == "down"] == [] and not boxes


def test_the_dialog_range_is_the_eds_limits_and_a_value_outside_them_is_refused(app, boxes, monkeypatch):
    od = _show(app)
    _connect(app)
    app.set_access_level(3)
    start = _settle(app)
    assert _write_object(app, od, "1600:00", "9", monkeypatch) == []  # UNSIGNED8 with HighLimit 8 in the file
    assert [b[0] for b in boxes] == ["showerror"] and "0～8" in boxes[0][2]
    assert [r for r in _sdo(app, start) if r[0] == "down"] == []


def test_a_write_only_maintenance_object_sends_its_command_without_a_read(app, boxes, monkeypatch):
    od = _show(app)
    _connect(app)
    app.set_access_level(3)
    start = _settle(app)
    _write_object(app, od, "300A", "0x27", monkeypatch)
    _until(app, lambda: _drive(app).maintenance == [0x27])
    assert [r for r in _sdo(app, start) if r[1] == 0x300A] == [("down", 0x300A, 0)] and not boxes


def test_at_level_3_a_write_is_refused_while_mit_streams_without_a_box(app, boxes, monkeypatch):
    od = _show(app)
    _connect(app)
    app.set_access_level(3)
    start = _settle(app)
    monkeypatch.setattr(app, "mit_active", lambda: True)
    app._note_until = 0.0
    _double_click(app, od, "1017")
    _pump(app, 0.3)
    assert not _object_dialogs(app) and not boxes and "MIT" in app.status_label.cget("text")
    assert [r for r in _sdo(app, start) if r[0] == "down"] == []


def test_a_control_that_is_on_refuses_the_dialog_in_the_status_bar(app, boxes, monkeypatch):
    od = _show(app)
    _connect(app)
    app.set_access_level(3)
    app.motor.write_net_io(1, confirm=True)
    start = _settle(app)
    app._note_until = 0.0
    _double_click(app, od, "1017")
    _pump(app, 0.3)
    assert not _object_dialogs(app) and "Net IO" in app.status_label.cget("text")
    assert [r for r in _sdo(app, start) if r[0] == "down"] == []
    app.motor.write_net_io(0, confirm=True)


def test_the_dialog_starts_from_the_value_the_drive_has_now(app, boxes):
    od = _show(app)
    _connect(app)
    app.set_access_level(3)
    od.tree.selection_set("1017")
    _until(app, lambda: od.tree.set("1017", "value") != "")
    _drive(app).od[(0x1017, 0)] = 42  # changed by someone else after the tab read it
    _double_click(app, od, "1017")
    _until(app, lambda: _object_dialogs(app))
    [dialog] = _object_dialogs(app)
    assert dialog.value.get() == "42"
    dialog.destroy()


def test_a_read_back_that_differs_says_written_not_failed(app, boxes, monkeypatch):
    od = _show(app)
    _connect(app)
    app.set_access_level(3)
    _settle(app)
    app._note_until = 0.0
    _drive(app).inject = "readback_mismatch"
    _write_object(app, od, "1017", "7", monkeypatch)
    _until(app, lambda: "讀回不符" in app.status_label.cget("text"))
    assert not boxes


def test_an_emergency_stop_while_the_confirm_is_open_writes_nothing(app, monkeypatch):
    shown = []
    monkeypatch.setattr("tkinter.messagebox.showwarning", lambda *a, **k: shown.append(a))
    od = _show(app)
    _connect(app)
    app.set_access_level(3)
    start = _settle(app)
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda *a, **k: app.emergency_stop() or True)
    _double_click(app, od, "1017")
    _until(app, lambda: _object_dialogs(app))
    [dialog] = _object_dialogs(app)
    dialog.value.set("5")
    dialog._ok()
    _pump(app, 0.5)
    assert not _object_dialogs(app) and shown and "1017h" in shown[0][1]
    assert [r for r in _sdo(app, start) if r[0] == "down" and r[1] == 0x1017] == []


_STOP_OBJECTS = {"3014": ("0", 0), "6040": ("2", 0x02)}


@pytest.mark.parametrize("iid", sorted(_STOP_OBJECTS))
def test_an_emergency_stop_while_the_confirm_is_open_still_sends_an_object_that_is_itself_a_stop(
    app, monkeypatch, iid
):
    shown = []
    monkeypatch.setattr("tkinter.messagebox.showwarning", lambda *a, **k: shown.append(a))
    od = _show(app)
    _connect(app)
    app.set_access_level(3)
    drive = _drive(app)
    start = _settle(app)
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda *a, **k: app.emergency_stop() or True)
    _double_click(app, od, iid)
    _until(app, lambda: _object_dialogs(app))
    [dialog] = _object_dialogs(app)
    text, value = _STOP_OBJECTS[iid]
    dialog.value.set(text)
    dialog._ok()
    _until(app, lambda: app.param_writes == 0)
    assert not shown and ("down", int(iid, 16), 0) in _sdo(app, start)
    assert drive.od[(0x3014, 0)] == 0 if iid == "3014" else drive.controlwords[-1:] == [value]


@pytest.mark.parametrize("iid", sorted(_STOP_OBJECTS))
def test_an_emergency_stop_keeps_a_queued_object_write_that_is_itself_a_stop(app, boxes, monkeypatch, iid):
    od = _show(app)
    _connect(app)
    app.set_access_level(3)
    start = _settle(app)
    gate = _queue_object_write(app, od, iid, _STOP_OBJECTS[iid][0], monkeypatch)
    app.emergency_stop()
    gate.set()
    _until(app, lambda: app.param_writes == 0)
    assert ("down", int(iid, 16), 0) in _sdo(app, start)


def test_a_stop_word_typed_in_the_od_tab_does_not_wait_for_the_job_the_worker_runs(app, boxes, monkeypatch):
    od = _show(app)
    _connect(app)
    app.set_access_level(3)
    drive = _drive(app)
    _settle(app)
    gate = _queue_object_write(app, od, "6040", "2", monkeypatch)
    try:
        _until(app, lambda: drive.controlwords[-1:] == [0x02], timeout=2.0)
    finally:
        gate.set()
    _until(app, lambda: app.param_writes == 0)
    assert od.tree.set("6040", "value").startswith("2 ") and not boxes


def test_an_enable_confirmed_before_a_stop_word_typed_in_the_od_tab_does_not_energize_the_motor(
    app, boxes, monkeypatch
):
    od = _show(app)
    _connect(app)
    app.set_access_level(3)
    drive = _drive(app)
    drive.ram[(1, 11)] = 5
    drive.ram[(5, 23)] = 500
    _settle(app)
    app.open_cia402()
    page = app.cia402.page
    page.do_prepare()
    _until(app, lambda: app.motor.cia402().prepared)
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda *a, **k: True)
    _double_click(app, od, "6040")
    _until(app, lambda: _object_dialogs(app))
    [dialog] = _object_dialogs(app)
    gate = threading.Event()
    app.worker.submit(lambda: gate.wait(5))
    page.do_enable()
    assert page._busy
    dialog.value.set("0")
    dialog._ok()
    try:
        _until(app, lambda: drive.controlwords[-1:] == [0x00], timeout=2.0)
    finally:
        gate.set()
    _until(app, lambda: not page._busy and app.param_writes == 0)
    _pump(app, 0.3)
    assert 0x0F not in drive.controlwords and app.motor.cia402().state() == "switch_on_disabled"


def test_a_stop_word_typed_in_the_od_tab_after_the_last_check_of_a_running_enable_does_not_energize_the_motor(
    app, boxes, monkeypatch
):
    od = _show(app)
    _connect(app)
    app.set_access_level(3)
    drive = _drive(app)
    drive.ram[(1, 11)] = 5
    drive.ram[(5, 23)] = 500
    _settle(app)
    app.open_cia402()
    page = app.cia402.page
    page.do_prepare()
    c = app.motor.cia402()
    _until(app, lambda: c.prepared)
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda *a, **k: True)
    _double_click(app, od, "6040")
    _until(app, lambda: _object_dialogs(app))
    [dialog] = _object_dialogs(app)
    past_the_last_check, stop_confirmed = threading.Event(), threading.Event()
    walk = c.enable_operation

    def enable_operation(**kwargs):
        past_the_last_check.set()
        stop_confirmed.wait(5)
        return walk(**kwargs)

    monkeypatch.setattr(c, "enable_operation", enable_operation)
    page.do_enable()
    _until(app, past_the_last_check.is_set)
    dialog.value.set("0")
    dialog._ok()
    try:
        _until(app, lambda: drive.controlwords == [0x00] and app.param_writes == 0, timeout=2.0)
    finally:
        stop_confirmed.set()
    _until(app, lambda: not page._busy)
    _pump(app, 0.3)
    assert set(drive.controlwords) == {0x00} and c.state() == "switch_on_disabled"


def test_a_stop_word_typed_in_the_od_tab_goes_through_the_queue_when_no_thread_can_start_for_it(
    app, boxes, monkeypatch
):
    od = _show(app)
    _connect(app)
    app.set_access_level(3)
    drive = _drive(app)
    _settle(app)
    start = threading.Thread.start

    def no_thread_for_the_stop(thread):
        if thread.name == "hmi-stop":
            raise RuntimeError("can't start new thread")
        start(thread)

    monkeypatch.setattr(threading.Thread, "start", no_thread_for_the_stop)
    gate = _queue_object_write(app, od, "6040", "2", monkeypatch)
    app.emergency_stop()
    # its own stops first: run after the typed word marked CiA 402 on, they add a disable voltage
    _until(app, lambda: not app.stopping())
    gate.set()
    _until(app, lambda: app.param_writes == 0)
    assert drive.controlwords == [0x02] and not app.cia402.page._od_writes


@pytest.mark.parametrize("fault", ["sdo_abort", "sdo_timeout"], ids=["refused", "lost"])
def test_a_stop_word_typed_in_the_od_tab_that_the_drive_did_not_confirm_is_an_error_box(
    app, boxes, monkeypatch, fault
):
    od = _show(app)
    _connect(app)
    app.set_access_level(3)
    drive = _drive(app)
    _settle(app)
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda *a, **k: True)
    _double_click(app, od, "6040")
    _until(app, lambda: _object_dialogs(app))
    [dialog] = _object_dialogs(app)
    _until(app, lambda: not app.worker.busy())
    drive.inject = fault
    dialog.value.set("2")
    dialog._ok()
    _until(app, lambda: app.param_writes == 0)
    _pump(app, 0.3)
    assert [(kind, title) for kind, title, *_ in boxes] == [("showerror", T("寫入 {o}", o="6040h"))]
    assert T("已寫入") not in app.status_label.cget("text")
    assert drive.controlwords == [0x02], "the stop word was not sent again"


def test_a_disconnect_during_the_read_back_of_a_typed_stop_word_closes_after_it_and_shows_no_error_box(
    app, boxes, monkeypatch
):
    od = _show(app)
    _connect(app)
    app.set_access_level(3)
    drive = _drive(app)
    _settle(app)
    motor, session = app.motor, app.controller.session
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda *a, **k: True)
    _double_click(app, od, "6040")
    _until(app, lambda: _object_dialogs(app))
    [dialog] = _object_dialogs(app)
    _until(app, lambda: not app.worker.busy())
    read_back_waits_for_another_call = motor._op_lock
    with read_back_waits_for_another_call:
        dialog.value.set("0")
        dialog._ok()
        _until(app, lambda: drive.controlwords == [0x00] and not motor.cia402().enabled, timeout=2.0)
        app.disconnect()
        _pump(app, 0.5)
        closed_before_the_read_back = session._closed.is_set()
    _until(app, lambda: session._closed.is_set() and app.param_writes == 0)
    _pump(app, 0.3)
    assert not closed_before_the_read_back
    assert not boxes and drive.controlwords == [0x00]


def test_a_disconnect_right_after_a_stop_word_typed_in_the_od_tab_closes_only_after_the_word_went_out(
    app, boxes, monkeypatch
):
    od = _show(app)
    _connect(app)
    app.set_access_level(3)
    drive = _drive(app)
    _settle(app)
    motor, session = app.motor, app.controller.session
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda *a, **k: True)
    _double_click(app, od, "6040")
    _until(app, lambda: _object_dialogs(app))
    [dialog] = _object_dialogs(app)
    _until(app, lambda: not app.worker.busy())
    stop_thread_paused, resume = threading.Event(), threading.Event()
    write_object = motor.write_object

    def paused_before_its_first_step(*args, **kwargs):
        stop_thread_paused.set()
        resume.wait(5)
        return write_object(*args, **kwargs)

    monkeypatch.setattr(motor, "write_object", paused_before_its_first_step)
    dialog.value.set("2")
    dialog._ok()
    _until(app, stop_thread_paused.is_set)
    app.disconnect()
    try:
        _pump(app, 0.5)
        closed_before_the_word = session._closed.is_set()
    finally:
        resume.set()
    _until(app, lambda: session._closed.is_set() and app.param_writes == 0)
    _pump(app, 0.3)
    assert not closed_before_the_word
    assert drive.controlwords[:1] == [0x02] and not boxes


def test_a_job_submitted_after_a_stop_job_runs_only_after_that_stop_ended(app):
    ran: list[str] = []
    stop_may_end = threading.Event()

    def stop():
        stop_may_end.wait(5)
        ran.append("stop")

    app.worker.submit(stop, now=True)
    app.worker.submit(lambda: ran.append("later"))
    try:
        _pump(app, 0.3)
        ran_before_the_stop_ended = list(ran)
    finally:
        stop_may_end.set()
    _until(app, lambda: len(ran) == 2)
    assert ran_before_the_stop_ended == [] and ran == ["stop", "later"]


def test_the_emergency_stop_drops_a_job_that_waits_for_a_stop_job_and_keeps_a_kept_one(app):
    ran: list[str] = []
    results: list = []
    stop_may_end = threading.Event()
    app.worker.submit(lambda: stop_may_end.wait(5), now=True)
    app.worker.submit(
        lambda: ran.append("confirmed before the emergency stop"), results.append, results.append
    )
    app.worker.submit(lambda: ran.append("kept"), keep=True)
    try:
        _pump(app, 0.3)
        app.emergency_stop()
    finally:
        stop_may_end.set()
    _until(app, lambda: results and ran)
    _pump(app, 0.3)
    assert ran == ["kept"] and isinstance(results[0], JobCancelled)


def test_net_io_all_off_drops_an_x_queued_from_the_od_tab(app, boxes, monkeypatch):
    """全部取消 is a stop for its axis (user 2026-12-01): an X other than 0 queued before it does not go out."""
    od = _show(app)
    _connect(app)
    app.set_access_level(3)
    page, drive = _net_io(app)
    _settle(app)
    gate = _queue_object_write(app, od, "3014", "1", monkeypatch)
    page.all_off()
    _until(app, lambda: not app.stopping())
    gate.set()
    _until(app, lambda: app.param_writes == 0)
    _pump(app, 0.3)
    assert drive.od[(0x3014, 0)] == 0


def test_an_od_x_confirmed_while_a_net_io_stop_still_runs_is_not_written(app, boxes, monkeypatch):
    """The dialog's count can already include 全部取消 (its row read ended just before the press): while that
    stop's thread runs, its X = 0 may already be out, so an X confirmed now would be the last X."""
    od = _show(app)
    _connect(app)
    app.set_access_level(3)
    page, drive = _net_io(app)
    _settle(app)
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda *a, **k: True)
    _double_click(app, od, "3014")
    _until(app, lambda: _object_dialogs(app))
    [dialog] = _object_dialogs(app)
    m, release = app.motor, threading.Event()
    real = m.stop_net_io

    def held(**kw):
        real(**kw)
        release.wait(5)

    monkeypatch.setattr(m, "stop_net_io", held)
    page.all_off()
    _until(app, app.stopping)
    dialog.net_io_stops = app.net_io_stop_count(m.node)
    dialog.value.set("1")
    dialog._ok()
    release.set()
    _until(app, lambda: not app.stopping() and app.param_writes == 0)
    _pump(app, 0.3)
    assert drive.od[(0x3014, 0)] == 0


def _hold_download(motor, monkeypatch, index: int = 0x6040):
    """The next download of `index` to `motor` goes out and then waits: (went out, let it return)."""
    in_flight, release = threading.Event(), threading.Event()
    real = motor._download

    def held(at, sub, value, what, size=2):
        real(at, sub, value, what, size)
        if at == index:
            in_flight.set()
            release.wait(5)

    monkeypatch.setattr(motor, "_download", held)
    return in_flight, release


@pytest.mark.parametrize("when", ["click", "confirm"])
@pytest.mark.parametrize("iid,text", [("3014", "1"), ("6040", "15")])
def test_minimaster_beside_an_od_write_that_can_move_refuses_it(multi, monkeypatch, when, iid, text):
    """Reviewer + Codex 5bee864 (F1): Mini-Master drives node 6; an OD 3014h or 6040h write on node 7 went out."""
    app = multi
    od = _show(app)
    app.set_access_level(3)
    app.select_axis(7)
    _pump(app, 0.3)
    drive7 = app.controller.transport.drives[7]
    drive7.ram[(1, 11)] = 5
    start = _settle(app)
    mm = app.minimaster
    if when == "click":
        _minimaster_holds_node_6(app, monkeypatch)
        monkeypatch.setattr("tkinter.messagebox.askyesno", lambda *a, **k: True)
    else:
        _recorder(app, monkeypatch)

        def yes(*a, **k):
            monkeypatch.setattr(mm, "drives", lambda: True)
            return True

        monkeypatch.setattr("tkinter.messagebox.askyesno", yes)
    _double_click(app, od, iid)
    _pump(app, 0.5)
    dialogs = _object_dialogs(app)
    assert not dialogs if when == "click" else len(dialogs) == 1
    for dialog in dialogs:
        dialog.value.set(text)
        dialog._ok()
    _until(app, lambda: app.param_writes == 0)
    _pump(app, 0.3)
    assert [r for r in _sdo(app, start) if r == ("down", int(iid, 16), 0)] == []
    assert drive7.od.get((0x3014, 0), 0) == 0 and not app.motor.cia402().enabled
    monkeypatch.setattr(mm, "drives", lambda: False)
    app.emergency_stop()
    _until(app, lambda: not app.stopping())


def _queue_object_write(app, od, iid: str, text: str, monkeypatch) -> threading.Event:
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda *a, **k: True)
    _double_click(app, od, iid)
    _until(app, lambda: _object_dialogs(app))
    [dialog] = _object_dialogs(app)
    gate = threading.Event()
    app.worker.submit(lambda: gate.wait(5))
    dialog.value.set(text)
    dialog._ok()
    return gate


@pytest.mark.parametrize("pressed_for", [6, 7])
def test_mit_disable_is_followed_by_a_stop_only_on_the_axis_it_was_pressed_for(
    multi, boxes, monkeypatch, pressed_for
):
    app = multi
    od = _show(app)
    app.set_access_level(3)
    drive = app.controller.transport.drives[6]
    drive.ram[(1, 11)] = 5
    _settle(app)
    in_flight, release = _hold_download(app.motor, monkeypatch)
    gate = _queue_object_write(app, od, "6040", "15", monkeypatch)
    group, _asked = _group(app, monkeypatch, nodes=(7,))
    if pressed_for == 7:
        group.enable()
        assert group.holds(app.controller.motors[7])
    gate.set()
    _until(app, in_flight.is_set)
    if pressed_for == 7:
        group.disable()
    else:
        app.mit.page.disable()
    release.set()
    _until(app, lambda: app.param_writes == 0)
    assert drive.controlwords == ([0x0F, 0x00] if pressed_for == 6 else [0x0F])


def _multidrive_ready(app, node: int = 6, *, moved: bool = False) -> None:
    app.controller.transport.drives[node].ram[(1, 11)] = 2
    app.controller.nmt_start(node, confirm=True)
    md = app.controller.motors[node].multidrive()
    md.prepare()
    if moved:
        md.svon(confirm=True)
        md.istop()


_AXIS_STOPS = {
    "Multi-Drive ISTOP all": lambda app: app.md_window.page.stop_all(),
    "Multi-Drive window closes": lambda app: app.md_window._close(),
    "MIT group Disable": lambda app: app.mit_group.page.disable(),
}


@pytest.mark.parametrize("stop", sorted(_AXIS_STOPS))
@pytest.mark.parametrize("when", ["queued", "on the wire"])
def test_a_stop_another_window_sends_the_axis_is_followed_by_the_object_writes_own_stop(
    multi, boxes, monkeypatch, stop, when
):
    app = multi
    od = _show(app)
    app.set_access_level(3)
    _multidrive_ready(app, moved=stop == "Multi-Drive window closes")
    drive = app.controller.transport.drives[6]
    start = _settle(app)
    in_flight, release = _hold_download(app.motor, monkeypatch, 0x3014)
    gate = _queue_object_write(app, od, "3014", "1", monkeypatch)
    if stop == "MIT group Disable":
        group, _asked = _group(app, monkeypatch, nodes=(6,))
        group.enable()
        assert group.holds(app.motor)
    if when == "on the wire":
        gate.set()
        _until(app, in_flight.is_set)
    _AXIS_STOPS[stop](app)
    gate.set()
    release.set()
    _until(app, lambda: app.param_writes == 0)
    x_downloads = [r for r in _sdo(app, start) if r == ("down", 0x3014, 0)]
    assert drive.od[(0x3014, 0)] == 0 and len(x_downloads) == (2 if when == "on the wire" else 0)


def test_mit_group_enable_and_the_axis_wait_for_a_cia402_object_write_on_its_way(multi, boxes, monkeypatch):
    app = multi
    od = _show(app)
    app.set_access_level(3)
    _settle(app)
    gate = _queue_object_write(app, od, "6040", "6", monkeypatch)
    group, _asked = _group(app, monkeypatch, nodes=(6,))
    try:
        group.enable()
        assert not group.active() and "Node 6" in group.note.cget("text")
        app.select_axis(7)
        assert app.motor.node == 6
    finally:
        gate.set()
        _until(app, lambda: app.param_writes == 0)
    app.motor.cia402().disable_voltage()
    assert app.control_holder(app.motor) is None


def test_a_stop_that_could_not_follow_an_object_write_is_a_box_even_while_mit_streams(
    app, boxes, monkeypatch
):
    od = _show(app)
    _connect(app)
    app.set_access_level(3)
    _drive(app).ram[(1, 11)] = 5
    _settle(app)
    in_flight, release = _hold_download(app.motor, monkeypatch)
    _write_object(app, od, "6040", "15", monkeypatch)
    _until(app, in_flight.is_set)
    app.mit.page.disable()
    transport = app.controller.transport
    transport.fail_send = True
    monkeypatch.setattr(app, "mit_active", lambda: True)  # a stream runs: other errors go to the status bar
    release.set()
    try:
        _until(app, lambda: app.param_writes == 0)
    finally:
        transport.fail_send = False
    cut_power = [b for b in boxes if b[0] == "showerror" and T("請立即切斷馬達電源！") in b[2]]
    assert cut_power and "6040h" in cut_power[0][2]
