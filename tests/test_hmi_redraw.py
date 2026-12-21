# ruff: noqa: F811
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


def test_diagnosis_scroll_is_synchronous_and_has_no_child_overlays(app):
    _connect(app)
    app.geometry("700x420")
    table = _show_diag(app).tree
    left, middle, right = table.trees
    rows = left.get_children()
    state_tags = middle.item("Diag17", "tags")
    assert {"io_on", "io_off"} & set(state_tags)
    for tree in table.trees:
        assert tree.get_children() == rows
        assert not any(child.winfo_ismapped() for child in tree.winfo_children())
    middle.focus_force()
    app.update()
    left.yview_moveto(0)

    def first():
        assert middle.item("Diag17", "tags") == state_tags
        views = [tree.yview()[0] for tree in table.trees]
        assert views[0] == views[1] == views[2]
        return views[0]

    assert first() == 0
    middle.event_generate("<MouseWheel>", delta=-120)
    assert first() > 0
    table.tk.call(table._ys.cget("command"), "moveto", 0)
    assert first() == 0
    if table.tk.call("tk", "windowingsystem") == "x11":
        right.event_generate("<Button-5>")
        assert first() > 0
        right.yview_moveto(0)
    middle.event_generate("<Next>")
    assert first() > 0
    middle.event_generate("<Prior>")
    assert first() == 0
    right.see(rows[-1])
    bottom = first()
    assert bottom > 0
    middle.focus(rows[0])
    middle.event_generate("<Down>")
    assert first() < bottom
    assert all(tree.focus() == rows[1] for tree in table.trees)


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
    table.middle.event_generate("<Shift-MouseWheel>", delta=-120)
    assert table.canvas.xview()[0] > 0
    table.canvas.xview_moveto(1)
    app.update()
    x, _, width, _ = table.right.bbox("Diag17", "desc")
    assert width >= tkfont.nametofont("TkDefaultFont").measure(text)
    edge = table.right.winfo_rootx() + x + width
    assert edge <= table.canvas.winfo_rootx() + table.canvas.winfo_width()
