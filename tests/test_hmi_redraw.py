# ruff: noqa: F811
import tkinter as tk

from test_hmi import _connect, _net_io, _show_diag, _until, app, multi  # noqa: F401

from dexmart_hmi import theme


def test_net_io_reuses_checkbuttons_and_updates_motion_colour(multi):
    page, drive = _net_io(multi, {(9, 1): 1})
    row = page._rows[0]
    assert str(row[-1].cget("fg")) == theme.DANGER
    drive.ram[(9, 1)] = 8
    page.refresh()
    _until(multi, lambda: 0 not in page.motion_bits)
    assert page._rows[0] == row and row[1].winfo_ismapped()
    assert str(row[-1].cget("fg")) == theme.TEXT
    drive.ram[(9, 1)] = 0
    page.refresh()
    _until(multi, lambda: 0 not in page._rows)
    assert not row[1].winfo_exists()


def _front_to_back(app):
    return [str(w) for w in reversed(app.tk.splitlist(app.tk.call("wm", "stackorder", ".")))]


def test_the_main_window_never_covers_the_other_windows_when_it_is_clicked(multi):
    """Meeting 2026-12-22: a click on IO in the main window hid the open charts behind it."""
    multi.deiconify()
    multi.open_axis_monitor(6)
    multi.open_axis_monitor(7)
    page = multi.axis_windows[6].page
    _until(multi, lambda: len(page.tree.get_children()) > 2 and not page._pending)
    key = page.tree.get_children()[0]
    page.tree.selection_set(key)
    page._open_chart(None)
    chart = page.charts[key]
    assert chart.title().startswith("Node 6")
    other = multi.axis_windows[7]
    # clear of the pointer: without a window manager (Xvfb) the focus goes to a window raised under it
    x, y = multi.winfo_pointerxy()
    multi.axis_windows[6].geometry(f"300x200+{x + 20}+{y + 20}")
    other.geometry(f"300x200+{x + 40}+{y + 40}")
    chart.geometry(f"300x200+{x + 60}+{y + 60}")
    multi.update()
    other.lift()
    chart.lift()
    chart.focus_force()
    multi.update()
    multi.lift()
    assert _front_to_back(multi)[0] == "."
    multi.focus_force()
    multi.update()
    order = _front_to_back(multi)
    assert order.index(str(chart)) < order.index(str(other)) < order.index(".")
    assert multi.focus_get().winfo_toplevel() is multi
    chart.withdraw()
    other.focus_force()
    multi.update()
    multi.focus_force()
    multi.update()
    assert not chart.winfo_viewable()
    page._open_chart(None)
    multi.update()
    assert chart.winfo_viewable()


def test_an_open_dialog_stays_in_front_of_the_other_windows(multi):
    multi.deiconify()
    multi.open_axis_monitor(7)
    dialog = tk.Toplevel(multi)
    multi.update()
    dialog.grab_set()
    multi.axis_windows[7].focus_force()
    multi.update()
    before = _front_to_back(multi)
    multi.event_generate("<FocusIn>")
    assert _front_to_back(multi) == before


def test_charts_of_a_separate_monitor_window_keep_running_when_the_axis_changes(multi):
    multi.open_axis_monitor(6)
    page = multi.axis_windows[6].page
    _until(multi, lambda: len(page.tree.get_children()) > 2 and not page._pending)
    key = page.tree.get_children()[0]
    page.tree.selection_set(key)
    page._open_chart(None)
    chart = page.charts[key]
    multi.select_axis(7)
    assert multi.motor.node == 7
    count = len(chart.data)
    _until(multi, lambda: len(chart.data) >= count + 2)
    assert chart.winfo_exists() and chart.title().startswith("Node 6")


def test_diagnosis_scroll_is_synchronous_and_has_no_child_overlays(app):
    _connect(app)
    app.geometry("700x420")
    table = _show_diag(app).tree
    c = table.canvas
    assert [w for w in table.winfo_children() if isinstance(w, tk.Canvas)] == [c]
    assert not c.winfo_children()
    rows = table.get_children()
    assert len(c.find_all()) == (len(rows) + 1) * 5
    c.focus_force()
    app.update()
    table.yview("moveto", 0)
    c.event_generate("<Button-1>", x=5, y=5)
    assert not table.selection()

    def first():
        top = c.canvasy(0)
        assert c.coords(table.header)[1] == top
        assert c.coords(table.labels[0])[1] == top + table.head // 2
        iid = table.identify_row(table.head)
        assert c.coords(table.rows[iid].background)[1] == top + table.head
        assert table.bbox(iid)[1] == table.head
        return top

    assert first() == 0
    c.event_generate("<MouseWheel>", delta=-120)
    assert first() == table.height
    assert not table.bbox(rows[0])
    table.tk.call(table._ys.cget("command"), "moveto", 0)
    assert first() == 0
    if table.tk.call("tk", "windowingsystem") == "x11":
        c.event_generate("<Button-5>")
        assert first() > 0
        table.yview("moveto", 0)
    c.event_generate("<Next>")
    assert first() > 0
    c.event_generate("<Prior>")
    assert first() == 0
    c.event_generate("<End>")
    bottom = first()
    assert bottom > 0
    assert table.bbox(rows[-1])[1] + table.height <= c.winfo_height()
    c.event_generate("<Home>")
    assert first() == 0
    table.see(rows[-1])
    assert first() == bottom
    c.event_generate("<Down>")
    assert first() < bottom
    assert table.selection() == (rows[1],)


def test_diagnosis_stable_width_and_unchanged_refresh(app, monkeypatch):
    _connect(app)
    diag = _show_diag(app)
    table = diag.tree
    c = table.canvas
    desc = table.rows["Diag17"].cells[-1]

    def unexpected(*args, **kwargs):
        raise AssertionError(args)

    assert not diag._pending
    with monkeypatch.context() as patch:
        for method in ("itemconfigure", "coords", "create_text", "create_rectangle", "delete"):
            patch.setattr(c, method, unexpected)
        patch.setattr(app.worker, "submit", lambda read, done, fail: done(list(diag.rows.values())))
        diag.refresh()

    table.set("Diag17", "value", "ON  12:DIR-OUT")
    table.set("Diag17", "value", "OFF  12:DIR-OUT")
    grown = c.coords(desc)[0]
    for state in ("ON", "OFF", "ON"):
        table.set("Diag17", "value", state + "  12:DIR-OUT")
        assert c.coords(desc)[0] == grown


def test_diagnosis_long_description_reachable_by_horizontal_scroll(app, monkeypatch):
    from tkinter import font as tkfont

    _connect(app)
    app.geometry("700x420")
    diag = _show_diag(app)
    monkeypatch.setattr(diag, "refresh", lambda: None)
    table = diag.tree
    text = "Long description " * 30
    table.set("Diag17", "desc", text)
    app.update()
    assert table.canvas.xview()[1] < 1
    table.canvas.event_generate("<Shift-MouseWheel>", delta=-120)
    assert table.canvas.xview()[0] > 0
    table.canvas.xview_moveto(1)
    app.update()
    x, _, width, _ = table.bbox("Diag17", "desc")
    assert width >= tkfont.nametofont("TkDefaultFont").measure(text)
    edge = table.canvas.winfo_rootx() + x + width
    assert edge <= table.canvas.winfo_rootx() + table.canvas.winfo_width()
