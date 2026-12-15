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


def test_diagnosis_stable_cell_avoids_redraw_and_follows_scroll(app, monkeypatch):
    _connect(app)
    diag = _show_diag(app)
    cells = diag.state_cells
    label = cells.labels["Diag17"]
    calls = []
    with monkeypatch.context() as patch:
        for method in ("configure", "place"):
            patch.setattr(label, method, lambda **kw: calls.append(kw))
        cells.sync()
        assert not calls
    diag.tree.configure(height=3)
    diag.tree.yview_moveto(1)
    app.update()
    diag.tree.see("Diag17")
    app.update()
    assert label.winfo_ismapped()
    assert label.winfo_y() == diag.tree.bbox("Diag17", "value")[1]


def test_windows_scroll_keeps_native_text_until_the_colours_catch_up(app):
    _connect(app)
    diag = _show_diag(app)
    cells = diag.state_cells
    cells._defer_scroll = True
    text = diag.tree.set("Diag17", "value")
    cells._scrolling()
    cells._scrolling()
    cells.sync()
    assert not cells.labels["Diag17"].winfo_manager()
    assert diag.tree.set("Diag17", "value") == text
    _until(app, lambda: cells.labels["Diag17"].winfo_ismapped())
    assert cells.labels["Diag17"].cget("text") == text
