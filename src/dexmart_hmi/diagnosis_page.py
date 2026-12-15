from dataclasses import replace

from . import theme
from .i18n import T
from .page_base import _PID, _PID_TOKEN, _UNKNOWN, Page, _desc_box, _no_data_file, _shown_driver, _stripe

# --------------------------------------------------------------------------- 診斷 (A_HMI §5)
_GROUP_SPELLING = {
    "IO State Ouput": "IO State Output"
}  # the DRIVERLIST files spell it so; they stay as published


class DiagnosisPage(Page):
    def __init__(self, master, app):
        super().__init__(master, app)
        self.desc = _desc_box(self)
        self.desc.pack(side="bottom", fill="x", pady=(4, 0))
        self.tree = theme.table(
            self,
            [
                ("name", T("項目"), 230, True),
                ("source", T("來源 / 參數"), 160, True),
                ("value", T("狀態 / 數值 / 功能"), 240, True),
                ("desc", T("說明"), 420, True),
            ],
        )
        self.tree.frame.pack(fill="both", expand=True)
        self.tree.bind("<Double-1>", self._edit)
        self.tree.bind("<<TreeviewSelect>>", self._show_desc)
        self.state_cells = theme.CellPaint(self.tree, "value")
        self.rows: dict = {}
        self._job = None
        self._pending = False
        self._read_gen = 0
        self.show_offline()

    def show_offline(self):
        if self.motor is not None:
            return
        self.tree.delete(*self.tree.get_children())
        self.rows = {}
        driver = _shown_driver(self)
        if driver is not None and not _no_data_file(self.tree, driver, (0,)):
            self._show_placeholders(driver.diagnosis)

    def on_connected(self, motor):
        super().on_connected(motor)
        self._read_gen += 1
        self.tree.delete(*self.tree.get_children())
        self.rows = {}
        self.refresh()
        if self._job is None:
            self._job = self.after(1000, self._tick)

    def on_disconnected(self):
        if self._job is not None:
            self.after_cancel(self._job)
            self._job = None
        self._read_gen += 1
        self.show_unknown()
        super().on_disconnected()
        if self.tree.exists("no-ddi2"):
            self.show_offline()

    def show_unknown(self):
        driver = self.motor.driver if self.motor else None
        if not self.tree.get_children() and driver is not None and driver.has_ddi2:
            self._show_placeholders(driver.diagnosis)
        for iid in self.tree.get_children():
            if iid != "no-ddi2" and not iid.startswith("g:"):
                self.tree.set(iid, "value", _UNKNOWN)
        self.state_cells.clear()

    def _show_placeholders(self, items):
        for d in items:
            if not d.hidden:
                self._put(d.key, d.group, (d.name, d.source, _UNKNOWN, d.description))
        _stripe(self.tree)

    def _put(self, key, group, row) -> bool:
        if not self.tree.exists(f"g:{group}"):
            shown = _GROUP_SPELLING.get(group, group)
            self.tree.insert("", "end", iid=f"g:{group}", values=(shown, "", "", ""), tags=("section",))
        if self.tree.exists(key):
            if self.tree.item(key, "values") != tuple(map(str, row)):
                self.tree.item(key, values=row)
            return False
        self.tree.insert("", "end", iid=key, values=row)
        return True

    def _tick(self):
        if self.motor is None:
            self._job = None
            return
        if self.shown():
            self.refresh()
        self._job = self.after(1000, self._tick)

    def refresh(self):
        m = self.motor
        if m is None or self._pending:
            return
        if _no_data_file(self.tree, m.driver, (0,)):
            self.rows = {}
            return
        self._pending = True
        gen = self._read_gen

        def done(rows):
            self._pending = False
            if self._read_gen != gen:
                return
            if isinstance(rows, BaseException):
                self._drop_resolved()
                self.show_unknown()
                return
            new = False
            for r in rows:
                if r.hidden:
                    continue
                value = "NA" if r.value is None else self._value_text(r)
                new |= self._put(r.key, r.group, (r.name, r.shown_source, value, r.description))
                self.rows[r.key] = r
            if new:
                _stripe(self.tree)
            self._mark_links()
            self._show_desc()  # the selected row's hint follows its new Source

        self.app.worker.submit(m.read_diagnosis, done, done)

    def _param_id(self, r) -> str | None:
        """The parameter a row's shown Source names. A resolved OP Data row names one only when this drive's
        catalog has it and its .mdi2 row is not reserved: A_HMI opens its modifier for any id, but an id we
        cannot edit, or one the parameter file calls reserved, keeps the row's hint."""
        match = _PID.search(r.shown_source or "")
        if r.resolved is None:
            return match[0] if match else None
        whole = _PID_TOKEN.search(r.resolved)  # the whole id: '103-05' names none
        if whole is None or whole[0] not in ((self.motor and self.motor.catalog) or {}):
            return None
        driver = self.motor.driver if self.motor else None
        row = driver.params.get(whole[0]) if driver else None
        return None if row is None or row.reserved else whole[0]

    def _drop_resolved(self) -> None:
        """A failed read: the drive's mode or digital number may have changed, so a resolved Source no longer
        holds. Those rows show the file's Source and its hint until a read succeeds."""
        for key, r in self.rows.items():
            if r.resolved is not None:
                self.rows[key] = replace(r, resolved=None)
                self.tree.set(key, "source", r.source)
        self._mark_links()
        self._show_desc()

    def _mark_links(self) -> None:
        """Link style for the rows that name a parameter, by what each shows now (a resolved row changes).
        An IO row's state cell alone is green (ON) or red (OFF) bold: theme.CellPaint."""
        self.state_cells.clear()
        for key, r in self.rows.items():
            tags = [t for t in self.tree.item(key, "tags") if t != "link"]
            if r.state is not None and r.value is not None and self.tree.set(key, "value") != _UNKNOWN:
                self.state_cells.paint(key, theme.OK if r.state else theme.DANGER)
            if self._param_id(r) is not None:
                tags.append("link")
            if tags != list(self.tree.item(key, "tags")):
                self.tree.item(key, tags=tags)

    @staticmethod
    def _value_text(r):
        """Every row's code named from its function list (A_HMI FormManage.cpp); an IOFunction row adds ON/OFF."""
        text = str(r.value)
        for part in (r.functions or r.description or "").replace(";", ",").split(","):
            k, _, v = part.strip().partition("=")
            if k.strip().lstrip("-").isdigit() and int(k) == r.value and v:
                text = f"{r.value}: {v.strip()}"
                break
        return text if r.state is None else f"{'ON' if r.state else 'OFF'}  {text}"

    def _show_desc(self, _event=None):
        sel = self.tree.selection()
        r = self.rows.get(sel[0]) if sel else None
        if r is None:
            self.desc.configure(text="")
            return
        hint = "" if self._param_id(r) else "　" + self._why_not(r)
        functions = f"\n{r.functions}" if r.functions else ""
        self.desc.configure(text=f"{r.name}\n{r.description}{functions}{hint}")

    @staticmethod
    def _why_not(r) -> str:
        """Why a row without a parameter number cannot be edited here. A Table03 row that gave no parameter
        (the drive's values name none, or the file's rule has no answer) points to the 03/04 groups."""
        if (r.source or "").startswith("Table03") and (r.resolved is None or _PID.search(r.resolved)):
            return T("此列由 03／04 組參數決定，請到參數分頁修改 03-xx／04-xx。")
        return T("此項為量測值，無法修改。")

    def _edit(self, event=None):
        # a double click edits the row under the pointer, never the selection; no pointer: the selected row
        r = self.rows.get(self.tree.identify_row(event.y) if event else next(iter(self.tree.selection()), ""))
        if r is None:
            return
        pid = self._param_id(r)
        if pid and self.app.mit_active():  # a keypad or level box is modal: it would hide the stop button
            self.app.info(r.name, T("MIT 控制執行中，請先停止再修改參數。"), parent=self)
        elif pid and self.motor is not None and self.motor is not self.app.motor:
            # the keypad writes the current axis: a window of another node must not open it
            self.app.info(r.name, T("要修改請先把目前軸切換到 Node {n}。", n=self.motor.node), parent=self)
        elif pid and self.motor and self.motor.catalog and pid in self.motor.catalog:
            self.app.pages["params"].edit(pid)
        elif not pid:
            self.app.info(r.name, self._why_not(r), parent=self)
