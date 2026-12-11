"""Pages laid out like A_HMI V3.00: 參數 (§3), 監視資料 (§4), 診斷 (§5), plus the MIT and Net IO tool windows."""

import csv
import math
import os
import re
import sys
import threading
import time
import tkinter as tk
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from tkinter import font as tkfont

from dexmart.cia402 import (
    BASIC_JOINT,
    HOMING,
    MODES,
    PROFILE_POSITION,
    PROFILE_TORQUE,
    PROFILE_VELOCITY,
    decode_state,
    homing_status,
)
from dexmart.driverlist import FileSet
from dexmart.errors import (
    ConfigError,
    DexmartError,
    PageChangedError,
    ReadbackError,
    SafetyError,
    SdoAbortError,
    SdoProtocolError,
    SessionClosedError,
)
from dexmart.motor import ENGINEER_LEVEL, NODE_ID_PARAM
from dexmart.params import LIMIT_TABLES
from dexmart.snapshot import Snapshot, load_pelb, save_pelb

from . import log, theme
from .fields import int_in, mit_range, snap_value, tau_refusal
from .i18n import T
from .minimaster import RunKind
from .param_search import param_matches
from .worker import JobCancelled, MitStreamer, brief, describe

_PID = re.compile(r"\d\d-\d\d")
_PID_TOKEN = re.compile(r"(?<![0-9A-Za-z-])\d\d-\d\d(?![0-9A-Za-z-])")


def _stripe(tree):
    """Zebra rows; section rows keep their own colour."""
    n = 0
    for iid in tree.get_children():
        tags = [t for t in tree.item(iid, "tags") if t != "odd"]
        if "section" in tags:
            n = 0
        else:
            if n % 2:
                tags.append("odd")
            n += 1
        tree.item(iid, tags=tags)


class Page(ttk.Frame):
    def __init__(self, master, app):
        super().__init__(master, padding=(2, 4, 2, 2))
        self.app = app
        self.motor = None

    def on_connected(self, motor):
        self.motor = motor

    def on_disconnected(self):
        self.motor = None

    def shown(self) -> bool:
        """The selected tab, or a page in a window of its own (AxisMonitorWindow) while that window is shown."""
        top = self.winfo_toplevel()
        if top is not self.app:
            return top.state() != "withdrawn"
        return str(self.app.notebook.select()) == str(self)


def _group_title(groups: dict[int, str], group: int) -> str:
    return groups.get(group) or f"P{group}"


def apply_notice(apply: str, target: str) -> str | None:
    """A_HMI's NeedConfigNotice / NeedRePowerNotice after a value or RAM write; none for a limit table. A D row
    written to RAM only gets none: power-on reloads RAM from EEP."""
    kind = apply.strip().upper()
    if kind == "C" and target in ("eep", "ram"):
        return T("請按 C (Configure) 生效")
    if kind == "D" and target == "eep":
        return T("請重新上電後生效")
    return None


def offline_files() -> tuple[dict[str, FileSet], str]:
    """Parameter files for the offline view: {label: FileSet}, plus a problem text ("" when none).
    Reads the folders only; no interface is opened."""
    from dexmart.driverlist import is_published, scan_files

    try:
        found = scan_files()
    except Exception as exc:  # a duplicate file set raises; the offline view then shows why
        return {}, brief(exc)
    labels = {}
    for (model, fw, version), fs in sorted(found.files.items()):
        where = T("內建") if fs.origin == "bundled" else T("外部") if is_published(fs) else T("外部，未驗證")
        labels[f"{model}{fw} V{version:04d}（{where}）"] = fs
    return labels, ""


def _desc_box(parent):
    label = ttk.Label(
        parent, text=T("說明"), style="Desc.TLabel", anchor="nw", justify="left", wraplength=900
    )
    label.bind("<Configure>", lambda e: label.configure(wraplength=max(200, e.width - 16)))
    return label


# --------------------------------------------------------------------------- 小算盤 (A_HMI §3.2)
_TABLE_LABELS = {"default": "預設值", "max": "最大值", "min": "最小值"}


class CalcDialog(tk.Toplevel):
    """Keypad dialog. 數值 writes EEP, Ram writes RAM; 預設值／最大值／最小值 are writable at access level 3 only
    (Motor enforces it at the download). Rows without an enum get a bit row (bits 15..0, each numbered above its
    cell) above the keypad, kept in step with the number; bits outside the row's writable mask are disabled
    (Motor refuses to change them). The number starts at the chosen target's current value, so a bit can be
    flipped without retyping the rest."""

    def __init__(self, app, pid: str, values: dict, on_written=None, target: str | None = None):
        super().__init__(app)
        m = app.motor
        # the file before the entry: a change between the two reads then refuses the write instead of passing it.
        # Identity, not model and version: an external file can be replaced on disk (a language reload, which
        # loads the same file again, also refuses; the keypad is reopened)
        self.motor, self.file = m, m.driver
        entry = m.catalog[pid]
        self.app, self.pid, self.entry, self.on_written = app, pid, entry, on_written
        self.title(f"{pid}: {entry.name}")
        self.resizable(False, False)
        self.configure(background=theme.BG)
        outer = ttk.Frame(self, padding=12)
        outer.pack()
        # bench 2026-11-16: 5 of 7 RAM writes went to EEP. `target`: the OD tab opens the table it shows
        self.target = tk.StringVar(value=target or app.calc_target)
        left = ttk.LabelFrame(outer, text=T("寫入對象"), padding=8)
        left.grid(row=0, column=0, sticky="ns", padx=(0, 12))
        tables = app.access_level >= ENGINEER_LEVEL
        self.target_buttons: dict[str, ttk.Radiobutton] = {}
        self.value_labels: dict[str, ttk.Label] = {}
        for r, (key, label, writable) in enumerate(
            (
                ("eep", T("數值"), True),
                ("default", T(_TABLE_LABELS["default"]), tables),
                ("max", T(_TABLE_LABELS["max"]), tables),
                ("min", T(_TABLE_LABELS["min"]), tables),
                ("ram", "Ram", True),
            )
        ):
            button = ttk.Radiobutton(
                left,
                text=label,
                variable=self.target,
                value=key,
                state="normal" if writable else "disabled",
                command=self._target_picked,
            )
            button.grid(row=r, column=0, sticky="w", pady=5)
            self.target_buttons[key] = button
            number = ttk.Label(left, text=str(values.get(key, "—")), width=8, anchor="e")
            number.grid(row=r, column=1, sticky="e")
            if values.get(key) is not None:  # A_HMI: a click copies the number into the display
                number.configure(cursor="hand2")
                number.bind("<Button-1>", lambda _e, v=values[key]: self._take(v))
            self.value_labels[key] = number
        right = ttk.Frame(outer)
        right.grid(row=0, column=1)
        self.values = values
        self._fresh = False
        self.display = tk.StringVar(value="")
        disp = tk.Entry(
            right,
            textvariable=self.display,
            font=(app.fonts["mono"], 18),
            justify="right",
            width=12,
            relief="solid",
            bd=1,
            highlightthickness=0,
        )
        disp.grid(row=0, column=0, columnspan=4, sticky="ew", pady=(0, 4), ipady=4)
        self.disp = disp
        disp.focus_set()
        self.hex_text = ttk.Label(right, text="", style="Muted.TLabel")
        self.hex_text.grid(row=1, column=2, columnspan=2, sticky="e", pady=(0, 6))
        ttk.Label(
            right, text=T("範圍 {lo} ~ {hi}", lo=entry.raw_min, hi=entry.raw_max), style="Muted.TLabel"
        ).grid(row=1, column=0, columnspan=2, sticky="w", pady=(0, 6))
        self.bits: list[tk.IntVar] = []
        if not entry.enum:
            bits = ttk.LabelFrame(right, text="Bit", padding=(6, 2))
            bits.grid(row=2, column=0, columnspan=4, sticky="ew", pady=(0, 6))
            self.bits = [tk.IntVar(value=0) for _ in range(16)]
            self.bit_labels: dict[int, tk.Label] = {}
            self.bit_numbers: dict[int, tk.Label] = {}
            for b in range(15, -1, -1):
                col = (15 - b) + (15 - b) // 4  # a spacer column after every 4 bits
                if b % 4 == 3 and b != 15:
                    tk.Frame(bits, width=8, bg=theme.BG).grid(row=1, column=col - 1)
                number = tk.Label(
                    bits, text=str(b), font=("TkSmallCaptionFont",), bg=theme.BG, fg=theme.MUTED
                )
                number.grid(row=0, column=col)
                self.bit_numbers[b] = number
                writable = bool(entry.writable_mask >> b & 1)
                cell = tk.Label(
                    bits,
                    textvariable=self.bits[b],
                    font=("TkFixedFont", 15, "bold"),
                    bg=theme.BG,
                    fg=theme.ACCENT if writable else theme.BORDER,
                    cursor="hand2" if writable else "",
                    padx=1,
                )
                cell.grid(row=1, column=col)
                if writable:
                    cell.bind("<Button-1>", lambda _e, b=b: self._flip(b))
                self.bit_labels[b] = cell
        self.display.trace_add("write", lambda *_a: self._show_bits())
        keys = [
            ("-", 3, 0),
            ("C", 3, 1),
            ("Back", 3, 2),
            ("7", 4, 0),
            ("8", 4, 1),
            ("9", 4, 2),
            ("4", 5, 0),
            ("5", 5, 1),
            ("6", 5, 2),
            ("1", 6, 0),
            ("2", 6, 1),
            ("3", 6, 2),
        ]
        style = dict(
            width=5,
            height=2,
            relief="flat",
            bg=theme.PANEL,
            activebackground=theme.HOVER,
            bd=0,
            highlightthickness=1,
            highlightbackground=theme.BORDER,
        )
        for text, r, c in keys:
            tk.Button(right, text=text, command=lambda t=text: self._key(t), **style).grid(
                row=r, column=c, padx=2, pady=2
            )
        tk.Button(right, text="0", command=lambda: self._key("0"), **{**style, "width": 11}).grid(
            row=7, column=0, columnspan=2, sticky="ew", padx=2, pady=2
        )
        tk.Button(
            right,
            text="OK",
            command=self._ok,
            width=7,
            relief="flat",
            bg=theme.ACCENT,
            fg=theme.ON_ACCENT,
            activebackground=theme.ACCENT_ACTIVE,
            activeforeground=theme.ON_ACCENT,
            font=("TkHeadingFont",),
        ).grid(row=3, column=3, rowspan=5, sticky="ns", padx=(6, 2), pady=2)
        self._target_picked()
        if entry.enum:
            ttk.Label(
                outer,
                text="  ".join(f"{k} = {v}" for k, v in entry.enum.items()),
                wraplength=theme.em(35),
                style="Muted.TLabel",
            ).grid(row=1, column=0, columnspan=2, pady=(10, 0), sticky="w")
        self.bind("<Return>", lambda _e: self._ok())
        self.bind("<Escape>", lambda _e: self.destroy())
        theme.center(self, app)
        theme.modal(self, app)

    def _target_picked(self):
        """The number starts at the chosen target's current value (blank when it was not read)."""
        current = self.values.get(self.target.get())
        self._take("" if current is None else current)

    def _take(self, value):
        self.display.set(str(value))
        self._fresh = True  # the first digit replaces the shown value, as on a calculator
        self.disp.select_range(0, "end")

    def _show_bits(self):
        try:
            raw = int(self.display.get())
        except ValueError:
            raw = None
        ok = raw is not None and 0 <= raw <= 0xFFFF
        self.hex_text.configure(text=f"0x{raw:04X}" if ok else "")
        if ok:
            for b, var in enumerate(self.bits):
                if var.get() != raw >> b & 1:
                    var.set(raw >> b & 1)

    def _flip(self, b: int):
        self.bits[b].set(1 - self.bits[b].get())
        self._bit_toggled()

    def _bit_toggled(self):
        self.display.set(str(sum(var.get() << b for b, var in enumerate(self.bits))))
        self._fresh = False

    def _key(self, text):
        value = self.display.get()
        if self._fresh and text not in ("C", "Back", "-"):
            value = ""
        self._fresh = False
        if text == "C":
            value = ""
        elif text == "Back":
            value = value[:-1]
        elif text == "-":
            value = value[1:] if value.startswith("-") else "-" + value
        else:
            value += text
        self.display.set(value)

    def _ok(self):
        target = self.target.get()
        table = target in LIMIT_TABLES
        try:
            raw = self.entry.check_raw(int(self.display.get()), table=table, ranged=not self.app.unrestricted)
        except Exception as exc:
            self.app.error(self.title(), str(exc), parent=self)
            return
        pid, m, entry, file = self.pid, self.motor, self.entry, self.file
        app, on_written, gen = self.app, self.on_written, self.app.stop_gen
        changed = T("Node {n}：驅動器型號已變更，{pid} 未寫入，請重新開啟。", n=m.node, pid=pid)
        if m is not app.motor or m.driver is not file:
            moved = T("Node {n}：目前軸已切換，{pid} 未寫入，請重新開啟。", n=m.node, pid=pid)
            app.warn(self.title(), changed if m is app.motor else moved, parent=self)
            self.destroy()
            return
        mit_only = pid != "01-11" and not table
        if app.refuse_while_controlled(self.title(), m, mit_only=mit_only):
            return
        old = self.values.get(target)
        if table:
            if old is None:  # the write compares the table with the value shown: there is none
                app.warn(
                    self.title(),
                    T(
                        "Node {n}：{pid} 的{table}未讀到，請重新讀取再寫入。",
                        n=m.node,
                        pid=pid,
                        table=T(_TABLE_LABELS[target]),
                    ),
                    parent=self,
                )
                return
            text = T(
                "Node {n}：把 {pid} 的{table}改為 {new}？\n{old} → {new}",
                n=m.node,
                pid=pid,
                table=T(_TABLE_LABELS[target]),
                old=old,
                new=raw,
            )
            if not app.ask(self.title(), text, parent=self, icon="warning"):
                return
        elif target == "eep":
            text = T(
                "Node {n}：把 {pid} 寫入 EEP？\n{old} → {new}\n斷電後仍保留。",
                n=m.node,
                pid=pid,
                old="?" if old is None else old,
                new=raw,
            )
            if pid == NODE_ID_PARAM:
                text += "\n\n" + T(
                    "這是 Node ID：重新上電後驅動器改用新的 Node，要到連線設定改成新的 Node 才連得上。"
                )
            elif "baud" in entry.name.lower():
                text += "\n\n" + T("這是通訊速率：重新上電後，轉接器與連線設定要改成相同的速率才連得上。")
            elif pid == "01-11":
                text += "\n\n" + T("這是控制模式：重新上電後驅動器以新的模式啟動。")
            if not app.ask(self.title(), text, parent=self, icon="warning"):
                return
        if not app.still_free_after_confirm(self.title(), m, gen, mit_only=mit_only):
            return
        self.destroy()

        def write():
            if m.driver is not file:  # a driver-file change queued before this write ran first
                raise SafetyError(changed)
            log.info("parameter write", node=m.node, pid=pid, target=target, value=raw)
            if not table:
                self.app.calc_target = target
            try:
                return m.write_raw(
                    pid,
                    raw,
                    target,
                    confirm=target != "ram",
                    driver=file,
                    stop=lambda: app.stop_gen != gen,
                    expected=old if table else None,  # compare-and-set against the value in the box
                )
            except ReadbackError as exc:  # the download was acknowledged: say so, not "write failed"
                return exc

        def reread_tables(_exc=None):
            """A table write that failed or was refused (the table changed since it was shown) leaves the
            shown tables stale, and a retry would compare against them again."""
            written = on_written
            if not table or written is None:
                return

            def show(values):
                if isinstance(values, BaseException) or app.motor is not m:
                    return
                for t, v in values.items():
                    written(pid, t, v)

            app.worker.submit(lambda: {t: m.read_raw(pid, t) for t in LIMIT_TABLES}, show, show)

        def done(back):
            if isinstance(back, BaseException):
                app.note(T("{pid} 已寫入，但讀回失敗：{e}", pid=pid, e=brief(back)), theme.DANGER)
                reread_tables()
                return
            if on_written:
                on_written(pid, target, back)
            written = T("{pid} 已寫入 {v}", pid=pid, v=back)
            app.note(written, theme.OK)
            if notice := apply_notice(entry.apply, target):
                app.after(0, lambda: app.info(T("提示資訊"), f"{written}\n{notice}"))

        app.run(write, done, T("寫入 {pid}", pid=pid), on_error=reread_tables)


# --------------------------------------------------------------------------- 參數 (A_HMI §3)


_UNKNOWN = "？"
_OBJECT_MISSING = 0x06020000


def _shown_driver(page):
    return page.motor.driver if page.motor else page.app.pages["params"].offline_driver


def _no_data_file(tree, driver, columns) -> bool:
    """True (and one message row in the given columns) when the driver file has no .ddi2: nothing is read."""
    if driver is not None and driver.has_ddi2:
        return False
    if not tree.exists("no-ddi2"):
        tree.delete(*tree.get_children())
        values = [""] * len(tree["columns"])
        for c in columns:
            values[c] = T("沒有 .ddi2 資料檔：監視／診斷不可用")
        tree.insert("", "end", iid="no-ddi2", values=values, tags=("section",))
    return True


class ParamsPage(Page):
    """Parameters of the current axis. Offline (no connection) a parameter file can be picked to see every row:
    every drive column (value, default, max, min, Ram) shows ？. Offline nothing is written or read."""

    def __init__(self, master, app):
        super().__init__(master, app)
        self.offline_catalog = None  # {pid: Entry} built from the picked file while not connected
        self.offline_groups: dict[int, str] = {}
        self.offline_driver = None
        self.offline_bar = ttk.Frame(self, padding=(0, 0, 0, 4))
        ttk.Label(self.offline_bar, text=T("離線檢視（未連線）：參數檔")).pack(side="left")
        self.offline_box = ttk.Combobox(self.offline_bar, state="readonly", width=34)
        self.offline_box.pack(side="left", padx=(6, 0))
        self.offline_box.bind("<<ComboboxSelected>>", lambda _e: self._offline_picked())
        self.offline_note = ttk.Label(self.offline_bar, text="", style="Muted.TLabel")
        self.offline_note.pack(side="left", padx=(10, 0))
        self._offline_files: dict[str, FileSet] = {}
        self.tree = theme.table(
            self,
            [
                ("addr", T("位址"), 70, False),
                ("id", "ID", 64, False),
                ("name", T("參數"), 340, True),
                ("eep", T("數值"), 80, False),
                ("default", T("預設值"), 80, False),
                ("max", T("最大值"), 80, False),
                ("min", T("最小值"), 80, False),
                ("ram", "Ram", 80, False),
            ],
        )
        self.desc = _desc_box(self)
        self.desc.pack(side="bottom", fill="x", pady=(4, 0))
        self.tree.frame.pack(side="top", fill="both", expand=True)
        self.search = tk.StringVar()
        self._matches: list[str] = []  # ids of the rows with the "match" tag, in table order
        self._cur = -1  # index in _matches of the selected match
        self.search_bar = ttk.Frame(self, padding=(0, 0, 0, 4))
        ttk.Label(self.search_bar, text=T("搜尋")).pack(side="left")
        self.search_entry = ttk.Entry(self.search_bar, textvariable=self.search, width=28)
        self.search_entry.pack(side="left", padx=(6, 0))
        self.search_count = ttk.Label(self.search_bar, text="", width=8)
        self.search_count.pack(side="left", padx=(8, 0))
        self.search_prev = ttk.Button(self.search_bar, text="▲", width=3, command=lambda: self._step(-1))
        self.search_prev.pack(side="left", padx=(4, 0))
        self.search_next = ttk.Button(self.search_bar, text="▼", width=3, command=lambda: self._step(1))
        self.search_next.pack(side="left", padx=(4, 0))
        self.search_bar.pack(side="top", fill="x", before=self.tree.frame)
        self.search.trace_add("write", lambda *_: self._rematch(jump=True))
        for key in ("<Return>", "<KP_Enter>"):
            self.search_entry.bind(key, lambda _e: self._step(1))
            self.search_entry.bind("<Shift-" + key[1:], lambda _e: self._step(-1))
        # no "break": the app-wide Esc emergency stop (bind_all) still runs; clearing waits for idle, so the stop goes first
        self.search_entry.bind("<Escape>", lambda _e: self.after_idle(lambda: self.search.set("")), add="+")
        self._show_offline()
        self.tree.bind("<<TreeviewSelect>>", self._show_desc)
        self.tree.bind("<Double-1>", self._edit)
        self.hold = tk.BooleanVar(value=False)
        self.interval = tk.DoubleVar(value=2.0)
        self.values: dict[str, dict[str, int]] = {}
        self._job = None
        self._pending = False

    def _show_offline(self):
        """Offline bar and table; the last picked file (settings 'offline_file') is shown again."""
        self.offline_bar.pack(side="top", fill="x", before=self.search_bar)
        self._offline_files, problem = offline_files()
        labels = list(self._offline_files)
        self.offline_box.configure(values=labels)
        # the part before the bracket: the word in the bracket follows the interface language
        wanted = (self.app.settings.get("offline_file") or "").split("（")[0]
        pick = next((x for x in labels if x.split("（")[0] == wanted), labels[0] if labels else "")
        self.offline_box.set(pick)
        self.offline_note.configure(text=problem)
        if pick:
            self._offline_picked()

    def _offline_picked(self):
        from dexmart.catalog import build_catalog
        from dexmart.driverlist import _load
        from dexmart.params import load_params

        label = self.offline_box.get()
        try:
            driver = _load(self._offline_files[label])
        except Exception as exc:
            self.offline_catalog, self.offline_groups, self.offline_driver = None, {}, None
            self.offline_note.configure(text=brief(exc))
        else:
            self.offline_catalog = build_catalog(driver, load_params())
            self.offline_groups = driver.groups
            self.offline_driver = driver
            self.offline_note.configure(text="")  # the manual (3.5) explains the ？ cells
            self.app.settings["offline_file"] = label
        if self.motor is None:
            self._fill()
            for key in ("monitor", "diag"):
                if key in self.app.pages:
                    self.app.pages[key].show_offline()

    def show_offline_file(self, key: tuple[str, str, int]):
        """Offline view: show the file (model, fw, version), as picked in 進階設定 → 驅動器型號."""
        for label, fs in self._offline_files.items():
            if (fs.model, fs.fw, fs.version) == key:
                self.offline_box.set(label)
                self._offline_picked()
                return

    def _offline_mismatch_note(self, motor):
        """Connecting from the offline view: say so when the drive uses another parameter file than the one shown."""
        fs = self._offline_files.get(self.offline_box.get())
        d = motor.driver
        if fs is None or (d is not None and (d.model, d.fw, d.version) == (fs.model, fs.fw, fs.version)):
            return
        now = f"{d.model}{d.fw} V{d.version:04d}" if d else T("無（只能原始讀寫）")
        self.app.note(
            T(
                "離線檢視的參數檔是 {a}；Node {n} 用的是 {b}，已改用馬達的參數檔。",
                a=self.offline_box.get(),
                n=motor.node,
                b=now,
            )
        )

    def _catalog(self):
        if self.motor is not None:
            return self.motor.catalog
        return self.offline_catalog

    def on_connected(self, motor):
        was_offline = self.motor is None
        super().on_connected(motor)
        if was_offline:
            self._offline_mismatch_note(motor)
        d = motor.driver
        for label, fs in self._offline_files.items() if d is not None else ():
            if (fs.model, fs.fw, fs.version) == (d.model, d.fw, d.version):
                # the next offline view (disconnect, next start) shows this drive's file, not the first of the list
                self.app.settings["offline_file"] = label
        self.offline_bar.pack_forget()
        self.values = {}
        self._fill()
        m = motor

        def read_tables():
            return {t: m.read_all(t).values for t in LIMIT_TABLES}

        def done(values):
            if self.motor is not m:
                return
            if isinstance(
                values, JobCancelled
            ):  # dropped by an emergency stop: the columns must not stay empty
                self.after(1000, lambda: self.motor is m and self.app.worker.submit(read_tables, done, done))
                return
            if isinstance(values, BaseException):
                return
            self.values.update(values)
            self._update_cells(("default", "max", "min"))

        if m.catalog is not None:
            self.app.worker.submit(read_tables, done, done)
        self.read_all()
        if self._job is None:
            self._job = self.after(1000, self._tick)

    def on_disconnected(self):
        if self._job is not None:
            self.after_cancel(self._job)
            self._job = None
        super().on_disconnected()
        self.values = {}
        self.tree.delete(*self.tree.get_children())
        self._rematch()
        self._show_offline()

    def _fill(self):
        keep = self._matches[self._cur] if self._cur >= 0 else None
        self._fill_tree()
        self._rematch(keep)

    def _fill_tree(self):
        self.tree.delete(*self.tree.get_children())
        m = self.motor
        if m is None:
            self._fill_offline()
            return
        if m.catalog is None:
            from dexmart.driverlist import EXTERNAL_DIR

            text = T(
                "此韌體（{fw}）沒有對應的參數檔；把 A_HMI 的 .mdi2／.ddi2 放到 {d} 後重新連線",
                fw=m.identity.firmware_version,
                d=EXTERNAL_DIR.resolve(),
            )
            self.tree.insert("", "end", iid="no-file", values=("", "", text), tags=("section",))
            return
        self._fill_rows(m.catalog, m.driver.groups if m.driver else {}, ("",) * 5)
        self._update_cells(("eep", "ram", "default", "max", "min"))

    def _fill_offline(self):
        if self.offline_catalog:
            self._fill_rows(self.offline_catalog, self.offline_groups, None)

    def _fill_rows(self, catalog, groups, cells):
        """Section rows and parameter rows. cells None (offline) shows ？ in every drive column."""
        group = None
        for pid, e in sorted(catalog.items()):
            g = int(pid[:2])
            if g != group:
                group = g
                self.tree.insert(
                    "", "end", iid=f"g{g}", values=("", "", _group_title(groups, g)), tags=("section",)
                )
            row = cells or ("？",) * 5
            name = (
                "-" if self.app.locked(e) else e.name
            )  # as A_HMI: an engineer-level row has no name at level 0
            self.tree.insert("", "end", iid=pid, values=(f"{e.eep_modbus:04X}h", f"{pid}:", name, *row))
        _stripe(self.tree)

    def _update_cells(self, columns):
        for col in columns:
            for pid, v in self.values.get(col, {}).items():
                if self.tree.exists(pid):
                    self.tree.set(pid, col, v)

    def _mark(self, pid: str, on: bool):
        if not self.tree.exists(pid):
            return
        tags = [t for t in self.tree.item(pid, "tags") if t != "match"]
        self.tree.item(pid, tags=[*tags, "match"] if on else tags)

    def _rematch(self, keep: str | None = None, jump: bool = False):
        """Tag the rows the search text finds. The selection moves only when the text changed (jump: first
        match) or after the rows were rebuilt (keep: the match that was selected); a periodic cell update
        never gets here."""
        for pid in self._matches:
            self._mark(pid, False)
        catalog = self._catalog() or {}
        found = param_matches(catalog, self.search.get(), self.app.locked_ids(catalog))
        self._matches = [pid for pid in found if self.tree.exists(pid)]
        for pid in self._matches:
            self._mark(pid, True)
        if not self._matches:
            self._cur = -1
            self.search_count.configure(text="0" if self.search.get().strip() else "")
        else:
            self._goto(self._matches.index(keep) if keep in self._matches and not jump else 0)

    def _goto(self, i: int):
        self._cur = i
        pid = self._matches[i]
        self.tree.selection_set(pid)
        self.tree.focus(pid)
        below = self.tree.next(pid)
        if below:  # see() alone leaves a row below the view cut off at the bottom edge
            self.tree.see(below)
        self.tree.see(pid)
        self.search_count.configure(text=f"{i + 1}／{len(self._matches)}")

    def _step(self, delta: int):
        if self._matches:
            self._goto((self._cur + delta) % len(self._matches))

    def _show_desc(self, _event=None):
        sel = self.tree.selection()
        catalog = self._catalog() or {}
        if not sel or sel[0] not in catalog:
            return
        e = catalog[sel[0]]
        if self.app.locked(e):
            self.desc.configure(text=f"{sel[0]}  " + T("此參數需要存取等級 3。"))
            return
        text = f"{sel[0]}  {e.name}\n{e.description}"
        if e.apply:
            text += "　" + T("（生效方式 {a}）", a=e.apply)
        self.desc.configure(text=text)

    def _edit(self, _event=None):
        sel = self.tree.selection()
        if not sel or self.app.require_motor() is None or sel[0] not in (self.motor.catalog or {}):
            return
        self.edit(sel[0])

    def may_edit(self, pid: str, info) -> bool:
        """False, and the user is told why, while MIT streams or when the parameter (`info`, its catalog row)
        needs access level 3."""
        if self.app.mit_active():  # the keypad and the level box are modal: they would hide the stop button
            log.info("refused while MIT", what="keypad", pid=pid)
            self.app.warn(T("參數"), T("MIT 控制執行中，請先停止再修改參數。"))
            return False
        if self.app.locked(info):
            self.app.require_level(pid)
            return False
        return True

    def edit(self, pid: str, target: str | None = None, current: int | None = None, then=None):
        """Open the keypad. The OD tab passes the table its row is in (`target`), the value it read there
        just before this call (`current`) and `then(pid, target, back)` to hear the write as this page does."""
        # the diagnosis page's parameter rows come here too
        if not self.may_edit(pid, self.motor.catalog[pid]):
            return
        if current is not None:
            self._written(pid, target, current)

        def written(*result):
            self._written(*result)
            if then is not None:
                then(*result)

        vals = {k: self.values.get(k, {}).get(pid) for k in ("eep", "default", "max", "min", "ram")}
        CalcDialog(self.app, pid, vals, written, target)

    def offline_file_set(self, model: str, version: int) -> FileSet | None:
        """The scanned parameter file whose Model + FW and version are these, or None (the OD tab's offline
        names: the folders are not scanned a second time)."""
        for fs in self._offline_files.values():
            if fs.model + fs.fw == model and fs.version == version:
                return fs
        return None

    def _written(self, pid, target, back):
        self.values.setdefault(target, {})[pid] = back
        if self.tree.exists(pid):
            self.tree.set(pid, target, back)

    def _tick(self):
        """RAM and EEP are re-read continuously while this page is shown (576 SDO reads, ~0.6 s per pass)."""
        if self.motor is None:
            self._job = None
            return
        if not self.hold.get() and self.shown():
            self.read_all()
        try:
            interval = max(1.0, float(self.interval.get()))
            interval = interval if math.isfinite(interval) else 2.0  # "inf" and "nan" are floats too
        except (tk.TclError, ValueError, OverflowError):
            interval = 2.0
        self._job = self.after(int(interval * 1000), self._tick)

    def read_all(self):
        m = self.motor
        if m is None or m.catalog is None or self._pending:
            return
        self._pending = True

        def read():
            return {t: m.read_all(t).values for t in ("ram", "eep")}

        def done(values):
            self._pending = False
            if isinstance(values, BaseException) or self.motor is not m:
                return  # shown in the status bar; the next pass retries
            self.values.update(values)
            self._update_cells(("ram", "eep"))

        self.app.worker.submit(read, done, done)

    # 檔案 menu (A_HMI §3.3, §3.4)
    def save_file(self):
        m = self.app.require_motor()
        if m is None:
            return
        path = filedialog.asksaveasfilename(
            title=T("參數另存為"),
            defaultextension=".PELB",
            filetypes=[(T("A_HMI 參數檔"), "*.PELB"), (T("JSON 快照"), "*.json")],
        )
        if not path:
            return

        def save():
            if path.lower().endswith(".json"):
                m.read_all("eep").save_json(path)
            else:
                save_pelb(path, m.read_pelb_columns())
            return path

        self.app.note(T("讀取參數中，請稍候…"), theme.MUTED)
        self.app.run(save, lambda p: self.app.info(T("參數另存為"), T("完成\n{p}", p=p)), T("參數另存為"))

    def open_file(self):
        path = filedialog.askopenfilename(
            title=T("開啟檔案"),
            filetypes=[
                (T("A_HMI 參數檔"), "*.PELB"),
                (T("JSON 快照"), "*.json"),
                (T("全部"), "*.*"),
            ],
        )
        if not path:
            return
        try:
            columns = {"eep": Snapshot.load_json(path)} if path.lower().endswith(".json") else load_pelb(path)
        except Exception as exc:
            self.app.error(T("開啟檔案"), str(exc))
            return
        FileWindow(self.app, path, columns)


class FileWindow(tk.Toplevel):
    """An opened parameter file (A_HMI §3.4): write one row, compare with the drive, write all to the drive."""

    def __init__(self, app, path, columns: dict[str, Snapshot]):
        super().__init__(app)
        self.app = app
        self.columns = columns
        self.motor = app.motor  # bound at open: a later axis switch must not redirect its writes
        offline = app.pages["params"].offline_box.get()
        self.title(
            f"{path}   Node {self.motor.node}"
            if self.motor
            else f"{path}   " + T("離線，參數檔：{f}", f=offline or "-")
        )
        self.geometry("980x600")
        self.configure(background=theme.BG)
        status = ttk.Frame(self, style="Status.TFrame", padding=(8, 3))
        status.pack(side="bottom", fill="x")
        self.status = ttk.Label(status, text="", style="Status.TLabel")
        self.status.pack(side="left")
        body = ttk.Frame(self, padding=6)
        body.pack(fill="both", expand=True)
        side = ttk.Frame(body, padding=(10, 0, 0, 0))
        side.pack(side="right", fill="y")
        self.drive_buttons = [
            ttk.Button(side, text=T("寫入驅動器"), command=self.write_all),
            ttk.Button(side, text=T("跟驅動器參數比較"), command=self.compare),
        ]
        for b in self.drive_buttons:
            b.pack(side="bottom", fill="x", pady=4)
        self.tree = theme.table(
            body,
            [
                ("addr", "Address", 70, False),
                ("id", "ID", 64, False),
                ("name", "Parameter", 300, True),
                ("eep", "Value", 80, False),
                ("default", "Def", 80, False),
                ("max", "Max", 80, False),
                ("min", "Min", 80, False),
                ("ram", "Ram", 80, False),
            ],
        )
        self.tree.frame.pack(side="left", fill="both", expand=True)
        self.tree.bind("<Double-1>", self._write_one)
        self._fill()
        self._sync_buttons()

    def _sync_buttons(self):
        """Write and compare need a connection: disabled while offline, enabled once connected."""
        if not self.winfo_exists():
            return
        state = ["disabled"] if self.app.motor is None else ["!disabled"]
        for b in self.drive_buttons:
            b.state(state)
        self.after(500, self._sync_buttons)

    def _bound_motor(self):
        """The motor this window was opened (or first used) with; None after an axis switch."""
        m = self.app.require_motor()
        if m is None:
            return None
        if self.motor is None:
            self.motor = m
            self.title(f"{self.title()}   Node {m.node}")
        if m is not self.motor:
            self.app.warn(
                T("開啟檔案"),
                T("這個參數檔視窗綁定 Node {n}；目前軸已切換，請切回或重新開啟檔案。", n=self.motor.node),
                parent=self,
            )
            return None
        return m

    def _fill(self, diff: set | None = None):
        diff = diff or set()
        self.tree.delete(*self.tree.get_children())
        m = self.app.motor
        self.shown_driver = m.driver if m else None
        params = self.app.pages["params"]
        catalog = (m.catalog if m else params.offline_catalog) or {}
        groups = (m.driver.groups if m.driver else {}) if m else params.offline_groups
        pids = sorted(set().union(*(snap.values for snap in self.columns.values())))
        group = None
        for pid in pids:
            g = int(pid[:2])
            if g != group:
                group = g
                self.tree.insert(
                    "", "end", iid=f"g{g}", values=("", "", _group_title(groups, g)), tags=("section",)
                )
            e = catalog.get(pid)
            name = ("-" if self.app.locked(e) else e.name) if e else ""
            row = [f"{e.eep_modbus:04X}h" if e else "", f"{pid}:", name]
            row += [
                self.columns[c].values.get(pid, "") if c in self.columns else ""
                for c in ("eep", "default", "max", "min", "ram")
            ]
            self.tree.insert("", "end", iid=pid, values=row)
        _stripe(self.tree)
        for pid in diff:
            if self.tree.exists(pid):
                self.tree.item(pid, tags=("diff",))

    def _refill_if_driver_changed(self, m) -> bool:
        if m.driver is self.shown_driver:
            return False
        self._fill()
        self.app.note(T("驅動器型號已變更，未寫入。"), theme.DANGER)
        return True

    def _write_one(self, _event):
        if self.app.mit_active():  # the confirm is a box: it would hide the stop button
            self.app.warn(T("寫入驅動器"), T("MIT 控制執行中，請先停止再寫入參數。"))
            return
        sel = self.tree.selection()
        m = self._bound_motor()
        if not sel or m is None or not _PID.fullmatch(sel[0]) or "eep" not in self.columns:
            return
        pid = sel[0]
        raw = self.columns["eep"].values.get(pid)
        if raw is None or not 1 <= int(pid[:2]) <= 9:
            return
        if self._refill_if_driver_changed(m):
            return
        driver = self.shown_driver
        if self.app.locked((m.catalog or {}).get(pid)):  # the same rule as the parameter page
            self.app.require_level(T("寫入 {pid}", pid=pid))
            return
        title, mit_only = T("寫入 {pid}", pid=pid), pid != "01-11"
        if self.app.refuse_while_controlled(title, m, mit_only=mit_only):
            return
        gen = self.app.stop_gen
        if not self.app.ask(
            T("寫入 {pid}: 數值", pid=pid), T("Node {n}：確定要寫入 {v} ?", n=m.node, v=raw), parent=self
        ):
            return
        if not self.app.still_free_after_confirm(title, m, gen, mit_only=mit_only):
            return
        self.app.run(
            lambda: m.write_raw(
                pid, raw, "eep", confirm=True, driver=driver, stop=lambda: self.app.stop_gen != gen
            ),
            lambda _r: (
                self.winfo_exists() and self.status.configure(text=T("{pid} 已寫入 {v}", pid=pid, v=raw))
            ),
            T("寫入 {pid}", pid=pid),
        )

    def compare(self):
        if self.app.mit_active():  # the result is a box: it would hide the stop button
            self.app.warn(T("跟驅動器參數比較"), T("MIT 控制執行中，請先停止再比較參數。"))
            return
        m = self._bound_motor()
        if m is None:
            return
        self.status.configure(text=T("進行中，請耐心等待…"))

        def read():
            return {t: m.read_all(t) for t in ("eep", "ram") if t in self.columns}

        def done(drive):
            if not self.winfo_exists():  # the window was closed while the read ran
                return
            diff = set()
            for target, snap in drive.items():
                diff |= {pid for pid, _a, _b in snap.diff(self.columns[target]) if 1 <= int(pid[:2]) <= 9}
            self._fill(diff)
            self.status.configure(text=T("完成"))
            self.app.info(T("完成"), T("總共有 {n} 處不一樣", n=len(diff)), parent=self)

        self.app.run(read, done, T("跟驅動器參數比較"))

    def write_all(self):
        title = T("將參數檔寫入驅動器")
        if self.app.mit_active():  # the confirm and the result are boxes: they would hide the stop button
            self.app.warn(title, T("MIT 控制執行中，請先停止再寫入參數。"))
            return
        m = self._bound_motor()
        if m is None or "eep" not in self.columns or self._refill_if_driver_changed(m):
            return
        from .copy_params import backup_dir, motor_offset_ids

        if self.app.refuse_while_controlled(title, m):
            return
        snapshot = self.columns["eep"]
        values = snapshot.writable_values()
        notes = []
        file_id = values.get(NODE_ID_PARAM)
        if file_id is not None and (file_id or 1) != m.node:  # a file from another drive: keep this node's id
            del values[NODE_ID_PARAM]
            notes.append(
                T("參數檔的 09-19（Node ID）是 {v}，與 Node {n} 不同，不會寫入。", v=file_id, n=m.node)
            )
        driver = self.shown_driver
        catalog = m.catalog or {}
        # at level 3 too: this button has no per-row choice, and a reserved row is never chosen by default
        reserved = {pid for pid in values if pid in catalog and catalog[pid].unnamed}
        engineer = (self.app.locked_ids(catalog) & values.keys()) - reserved
        for pid in engineer | reserved:
            del values[pid]
        if engineer:
            notes.append(T("工程級參數 {k} 個不會寫入（需要存取等級 3）。", k=len(engineer)))
        if reserved:
            notes.append(T("參數檔標為保留的參數 {k} 個不會寫入。", k=len(reserved)))
        self.status.configure(text=T("讀取驅動器並備份中…"))
        stamp = time.strftime("%Y%m%d-%H%M%S")
        gen = self.app.stop_gen

        def failed(_exc):
            if self.winfo_exists():
                self.status.configure(text=T("未寫入"))

        def called_off() -> bool:
            """The read and the confirm box take seconds: a stop, a disconnect, a closed window or a control
            window that took the axis meanwhile all mean nothing is written."""
            if not self.winfo_exists():
                return True
            controller = self.app.controller
            gone = controller is None or controller.motors.get(m.node) is not m
            if gone or self.app.stop_gen != gen or self.app.refuse_while_controlled(title, m):
                self.status.configure(text=T("未寫入"))
                return True
            if self.app.mit_active():  # MIT started on another axis: the next box would hide its stop button
                self.app.warn(title, T("MIT 控制執行中，請先停止再寫入參數。"))
                self.status.configure(text=T("未寫入"))
                return True
            if self.app.locked_ids(m.catalog) & values.keys():  # the level dropped since the rows were chosen
                self.status.configure(text=T("存取等級已變更，未寫入。"))
                return True
            if m.driver is not driver:
                self.status.configure(text=T("驅動器型號已變更，未寫入。"))
                return True
            return False

        def write():
            if m.driver is not driver:
                raise SafetyError(T("驅動器型號已變更，未寫入。"))
            return m.write_many(
                values, "eep", confirm=True, stop=lambda: self.app.stop_gen != gen, driver=driver
            )

        def read():  # nothing is written without a backup of what the drive holds now
            before = m.read_all("eep")
            folder = backup_dir()
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / f"eep-node{m.node}-{stamp}.json"
            before.save_json(path)
            return before, path, m.check_many(values, "eep")

        def ready(result):
            before, path, refused = result
            if called_off():
                return
            skipped = [pid for pid in sorted(refused) if before.values.get(pid) != values[pid]]
            for pid in refused:
                del values[pid]
            not_sent = []
            if skipped:
                log.info("file write: rows not sent", node=m.node, rows={p: str(refused[p]) for p in skipped})
                not_sent.append(
                    T("驅動器或參數檔不接受的參數 {k} 個不會寫入：", k=len(skipped))
                    + "".join(f"\n{pid}：{brief(refused[pid])}" for pid in skipped[:8])
                    + ("\n" + "、".join(skipped[8:]) if len(skipped) > 8 else "")  # every id stays named
                )
            changed = sorted(pid for pid, v in values.items() if before.values.get(pid) != v)
            if not changed:
                self.status.configure(text=T("完成"))
                kept_back = notes + not_sent
                same = T("沒有要寫入的參數。") if kept_back else T("參數檔與驅動器相同，沒有要寫入的參數。")
                self.app.info(title, "\n\n".join([same, *kept_back]), parent=self)
                return
            lines = [
                T(
                    "Node {n}：將把 {k} 個與驅動器不同的參數寫入 EEP。\n寫入前的參數已備份到：\n{p}",
                    n=m.node,
                    k=len(changed),
                    p=path,
                )
            ]
            firmware = m.identity.firmware_version
            if snapshot.firmware and snapshot.firmware != firmware:
                lines.append(
                    T(
                        "參數檔的韌體是 {a}，驅動器是 {b}：不同韌體的參數可能不相容。",
                        a=snapshot.firmware,
                        b=firmware,
                    )
                )
            calibration = set(motor_offset_ids(m))  # once: it may read the firmware's file from disk
            own = [pid for pid in changed if pid in calibration]
            if own:
                lines.append(
                    T(
                        "包含這顆馬達自己的校正值（{l}）：參數檔如果來自別顆馬達，請按「否」。",
                        l=", ".join(own[:8]) + ("…" if len(own) > 8 else ""),
                    )
                )
            lines += notes + not_sent
            if not self.app.ask(title, "\n\n".join(lines), parent=self, icon="warning"):
                self.status.configure(text=T("未寫入"))
                return
            if called_off():  # the box runs the event loop: an Enable or a stop may have come in
                return
            self.status.configure(text=T("進行中，請耐心等待…"))

            self.app.run(
                write,
                done,
                T("寫入驅動器"),
                on_error=failed,
                writes_params=True,
            )

        def done(results):
            if not self.winfo_exists():
                return
            failed = [f"{r.id}: {r.error}" for r in results if r.status == "failed"]
            count = {k: sum(r.status == k for r in results) for k in ("written", "unchanged", "not_run")}
            summary = T(
                "已寫入 {w} 列，相同略過 {u} 列，未執行 {n} 列。",
                w=count["written"],
                u=count["unchanged"],
                n=count["not_run"],
            )
            self.status.configure(text=(T("寫入失敗") if failed else T("完成")) + "　" + summary)
            if failed:
                self.app.error(T("寫入驅動器"), "\n".join(failed) + "\n\n" + summary, parent=self)
            elif count["not_run"]:  # stopped part-way: the EEP now holds a mix of old and new values
                self.app.warn(
                    T("寫入驅動器"),
                    T("只寫入了一部分參數：驅動器的 EEP 現在是新舊混合。請再寫入一次，或開啟備份檔寫回。")
                    + "\n\n"
                    + summary,
                    parent=self,
                )
            else:
                self.app.info(T("提示資訊"), T("完成!\n驅動器需要重新上電才會生效"), parent=self)

        self.app.run(read, ready, T("寫入驅動器"), on_error=failed)


# --------------------------------------------------------------------------- 監視資料 (A_HMI §4)
class MonitorPage(Page):
    def __init__(self, master, app, *, dynamic: bool = True):
        super().__init__(master, app)
        side = ttk.Frame(self, padding=(10, 0, 4, 0))
        side.pack(side="right", fill="y")
        box = ttk.LabelFrame(side, text=T("監視項目"), padding=10)
        box.pack(fill="x")
        self.kind = tk.StringVar(value="monitor")
        self.page = tk.StringVar(value="Page0")
        self.history = tk.StringVar(value="Alarm")
        self.page_box = ttk.Combobox(
            box, textvariable=self.page, values=["Page0"], state="readonly", width=11
        )
        self.user_box = ttk.Combobox(box, values=["User"], state="readonly", width=11)
        self.user_box.set("User")
        self.hist_box = ttk.Combobox(
            box,
            textvariable=self.history,
            values=["Alarm", "COM_Error"],
            state="readonly",
            width=11,
        )
        self.source_buttons = []
        sources = (
            ("Dynamic", "dynamic", self.page_box),
            ("Monitor", "monitor", self.user_box),
            (T("歷史紀錄"), "history", self.hist_box),
        )
        # without Dynamic (it writes RAM 09-17), page_box stays ungridded; on_connected still configures it
        for r, (label, value, widget) in enumerate(s for s in sources if dynamic or s[1] != "dynamic"):
            button = ttk.Radiobutton(
                box, text=label, variable=self.kind, value=value, command=self._source_changed
            )
            button.grid(row=r, column=0, sticky="w", pady=5)
            self.source_buttons.append(button)
            widget.grid(row=r, column=1, padx=(8, 0))
            widget.bind(
                "<<ComboboxSelected>>", lambda _e, v=value: (self.kind.set(v), self._source_changed())
            )
        self.hold = tk.BooleanVar(value=False)
        ttk.Checkbutton(box, text=T("暫停更新"), variable=self.hold).grid(
            row=3, column=0, columnspan=2, sticky="w", pady=(10, 0)
        )
        ttk.Label(box, text=T("實際更新週期")).grid(row=4, column=0, sticky="w", pady=(10, 0))
        self.period_label = ttk.Label(box, text="", style="Muted.TLabel")
        self.period_label.grid(row=4, column=1, sticky="w", padx=(8, 0), pady=(10, 0))
        self.hold.trace_add("write", lambda *_: self._reset_period())
        self.interval = tk.IntVar(value=app.settings.get("monitor_ms", theme.MONITOR_MS))
        logger = ttk.LabelFrame(side, text=T("數據紀錄器"), padding=10)
        logger.pack(side="bottom", fill="x", pady=(0, 4))
        self.log_btn = ttk.Button(logger, text=T("開始"), command=self.toggle_logger)
        self.log_btn.pack(ipady=8, fill="x")
        self.log_info = ttk.Label(logger, text="", style="Muted.TLabel", wraplength=theme.em(13))
        self.log_info.pack(anchor="w", pady=(6, 0))
        self.tree = theme.table(
            self,
            [
                ("addr", T("位址"), 70, False),
                ("key", T("代碼"), 70, False),
                ("name", T("項目"), 220, True),
                ("value", T("數值"), 90, False),
                ("desc", T("說明"), 520, True),
            ],
        )
        self.tree.frame.pack(side="left", fill="both", expand=True)
        self.tree.bind("<Double-1>", self._open_chart)
        self.readings: dict = {}
        self.items: dict = {}
        self.charts: dict = {}
        self._log_file = None
        self._log_rows = 0
        self._job = None
        self._pending = False
        self._due = False
        self._done_at: list[float] = []
        self._read_gen = 0
        self._backoff = 0
        self._dynamic_ok = False
        self.show_offline()

    def _use_driver(self, driver):
        pages = sorted(p for p in (driver.dynamic if driver else {}) if p <= 3)
        names = [f"Page{p}" for p in pages]
        self.page_box.configure(values=names)
        if names and self.page.get() not in names:
            self.page.set(names[0])
        groups = list(driver.monitor) if driver else []
        self.user_box.configure(values=groups or ["User"])
        self.user_box.set("User" if "User" in groups or not groups else groups[0])
        self.kind.set("monitor")
        self._source_changed()

    def show_offline(self):
        if self.motor is None:
            self._use_driver(_shown_driver(self))

    def on_connected(self, motor):
        super().on_connected(motor)
        self._dynamic_ok = False  # Dynamic writes RAM 09-17: ask again for every axis
        self._use_driver(motor.driver)
        self._backoff = 0
        if self._job is None:
            self._tick()

    def on_disconnected(self):
        if self._job is not None:
            self.after_cancel(self._job)
            self._job = None
        self._stop_logger()
        for chart in list(self.charts.values()):
            chart._close()
        self._read_gen += 1
        self._reset_period()
        self.show_unknown()
        super().on_disconnected()
        if self.tree.exists("no-ddi2"):
            self.show_offline()

    def follow_page(self, m) -> None:
        """驅動器資料 changed m's page: the page box shows m.dynamic_page (A_HMI keeps one page index for
        Dynamic and HWInfor). A page Dynamic does not list ends Dynamic, which could not read it."""
        page = m.dynamic_page
        if m is not self.motor or page is None or self.page.get() == f"Page{page}":
            return
        if f"Page{page}" not in self.page_box.cget("values"):
            if self.kind.get() == "dynamic":
                self.kind.set("monitor")
                self._source_changed()
            return
        self.page.set(f"Page{page}")
        if self.kind.get() == "dynamic":
            self._source_changed()

    def _source_changed(self):
        self._stop_logger()  # columns would shift
        self._backoff = 0
        if self.kind.get() == "dynamic" and not self._dynamic_ok and self.motor is not None:
            if self.app.mit_active():
                self.app.warn("Dynamic", T("MIT 控制執行中，請先停止再切換到 Dynamic。"))
                self.kind.set("monitor")
            elif self.app.confirm("Dynamic", T("讀 Dynamic 頁會寫 RAM 09-17（選頁）。繼續？")):
                self._dynamic_ok = True
            else:
                self.kind.set("monitor")
        if self.kind.get() == "dynamic" and self.motor is not None:
            self.motor.dynamic_page = int(self.page.get()[4:] or 0)
        self._read_gen += 1
        self.tree.delete(*self.tree.get_children())
        driver = _shown_driver(self)
        items = []
        if driver is not None:
            kind = self.kind.get()
            if kind == "monitor":
                items = driver.monitor.get(self.user_box.get(), [])
            elif kind == "dynamic":
                items = driver.dynamic.get(int(self.page.get()[4:] or 0), [])
            elif self.history.get() == "Alarm":
                items = driver.alarm_history
            else:
                items = driver.com_error_history
        self.items = {i.key: i for i in items}
        if self.motor is None and driver is not None and not _no_data_file(self.tree, driver, (2,)):
            self.show_unknown()
        self.restart_ticks()  # a slow backoff tick would leave the cleared table empty

    def _reader(self):
        m, kind = self.motor, self.kind.get()
        if kind == "monitor":
            group = self.user_box.get()
            return lambda: m.read_monitor(group=group)
        if kind == "dynamic":  # the page is m.dynamic_page when the job runs: a page change may run first
            app, gen = self.app, self.app.stop_gen
            return lambda: m.read_dynamic(stop=lambda: app.stop_gen != gen)
        hist = self.history.get()
        if hist == "Alarm":
            return m.read_alarm_history
        return m.read_com_error_history

    def refresh(self):
        if self.motor is None or self._pending or _no_data_file(self.tree, self.motor.driver, (2,)):
            return
        if self.kind.get() == "dynamic" and not self._dynamic_ok:
            return  # the RAM 09-17 confirm box is still open; its event loop runs this poll
        reader = self._reader()
        self._pending = True
        gen = self._read_gen

        def done(result):
            self._pending = False
            due, self._due = self._due, False
            if self._read_gen != gen:
                if due and not self.hold.get() and not self.app.stopping():
                    self.refresh()  # the new source's own tick found this stale read running: it is that read
                return
            if isinstance(result, SdoAbortError) and result.code == _OBJECT_MISSING:
                self._backoff = 5
                self._reset_period()
                self._show_not_provided()
                return
            if isinstance(result, BaseException):
                self._backoff = min(self._backoff + 1, 5)  # keep trying, slower, until the link answers
                self._reset_period()
                self.show_unknown()
                return
            self._backoff = 0
            self.readings = result
            self._show(result)
            self._note_period()
            if due:
                self._catch_up()

        self.app.worker.submit(reader, done, done)

    def _catch_up(self):
        """A tick came while the last read ran: read again now, unless that would put a read ahead of a stop or
        another job (the next tick reads then)."""
        if not self.hold.get() and not self.app.motion_active() and not self.app.worker.busy():
            self.refresh()

    def restart_ticks(self):
        """The interval or the source changed: forget the old period and tick now, not after the old wait."""
        self._reset_period()
        if self._job is not None:
            self.after_cancel(self._job)
            self._tick()

    def _note_period(self):
        self._done_at = [*self._done_at[-7:], time.monotonic()]
        if len(self._done_at) > 1:
            ms = (self._done_at[-1] - self._done_at[0]) / (len(self._done_at) - 1) * 1000
            self.period_label.configure(text=f"{ms:.0f} ms")

    def _reset_period(self):
        self._done_at = []
        self._due = False
        self.period_label.configure(text="")

    def _show_not_provided(self):
        if self.tree.exists("not-provided"):
            return
        self.tree.delete(*self.tree.get_children())
        controller = self.app.controller
        if controller is not None and controller.can_frames:
            text = T("此驅動器韌體經 CAN 不提供這組監視（物件不存在）；請改用 UART 連線讀取")
        else:
            text = T("此驅動器韌體不提供這組監視（物件不存在）")
        self.tree.insert("", "end", iid="not-provided", values=("", "", text, "", ""), tags=("section",))

    def show_unknown(self):
        if self.tree.exists("not-provided"):
            self.tree.delete("not-provided")
        if self.tree.exists("no-ddi2"):
            return
        missing = [(key, i) for key, i in self.items.items() if not self.tree.exists(key)]
        for key, i in missing:
            self.tree.insert(
                "", "end", iid=key, values=(f"{i.modbus:04X}h", key, i.name, _UNKNOWN, i.description)
            )
        if missing:
            _stripe(self.tree)
        for iid in self.tree.get_children():
            self.tree.set(iid, "value", _UNKNOWN)

    def _show(self, readings):
        new = False
        for key, r in readings.items():
            item = self.items.get(key)
            addr = f"{item.modbus:04X}h" if item else ""
            row = (addr, key, r.name, r.value, r.description)
            if self.tree.exists(key):
                self.tree.item(key, values=row)
            else:
                self.tree.insert("", "end", iid=key, values=row)
                new = True
        unread = [iid for iid in self.tree.get_children() if iid not in readings]
        self.tree.delete(*unread)
        if new or unread:
            _stripe(self.tree)
        for key, chart in list(self.charts.items()):
            r = readings.get(key)
            if r is not None:
                chart.add(r.value)
        if self._log_file is not None:  # A_HMI §4.6: sample time, then Data01..DataN, tab-separated text
            now = datetime.now()
            row = [f"{now:%Y/%m/%d}", f"{now:%H:%M:%S}.{now.microsecond // 1000:03d}"]
            row += [str(r.value) for r in readings.values()]
            self._log_file.write("\t".join(row) + "\n")
            self._log_rows += 1
            self.log_info.configure(text=T("已紀錄 {n} 筆", n=self._log_rows))

    def _tick(self):
        """Runs from connect to disconnect. SDO polling also resets the drive's 05-23 CAN timeout."""
        if self.motor is None:
            self._job = None
            return
        if not self.hold.get():
            if self._pending:
                self._due = True
            self.refresh()
        try:
            interval = min(int(self.interval.get()), 5000)
        except (tk.TclError, ValueError, OverflowError):
            interval = theme.MONITOR_MS
        floor = theme.MONITOR_MOTION_MS if self.app.motion_active() else theme.MONITOR_MIN_MS
        self._job = self.after(max(floor, interval) * (1 + self._backoff * 3), self._tick)

    def clear_history(self, kind: str = ""):
        """kind "alarm" (Alarm and 1003h), "com" (COM_Error) or "" (all three). No access level (A_HMI)."""
        title, text = {
            "alarm": (T("清除異常紀錄"), T("清除 Alarm 與 1003h 錯誤歷史？無法復原。")),
            "com": (T("清除通訊異常紀錄"), T("清除 COM_Error 歷史？無法復原。")),
        }.get(kind, (T("清除歷史紀錄"), T("清除 Alarm、COM_Error 與 1003h 錯誤歷史？無法復原。")))
        m = self.app.require_motor()
        if m and self.app.confirm(title, text):
            can_frames = self.app.controller.can_frames

            def clear():
                if kind != "com":
                    m.clear_alarm_history(confirm=True)
                    if can_frames:  # 1003h is a CANopen object; a UART link has no such register
                        m.clear_error_history(confirm=True)
                if kind != "alarm":
                    m.clear_com_error_history(confirm=True)

            self.app.run(clear, lambda _r: self.app.note(T("歷史紀錄已清除"), theme.OK), title)

    def _open_chart(self, _event):
        sel = self.tree.selection()
        if not sel or self.motor is None:
            return
        key = sel[0]
        if key not in self.items:
            return
        if key in self.charts:
            self.charts[key].lift()
            return
        name = self.tree.set(key, "name") or key
        self.charts[key] = ChartWindow(self, key, f"{key}  {name}")

    # 數據紀錄器 (A_HMI §4.6)
    def toggle_logger(self):
        if self._log_file is not None:
            self._stop_logger()
            return
        path = filedialog.asksaveasfilename(
            title=T("數據紀錄器"), defaultextension=".txt", filetypes=[("DataLogger", "*.txt")]
        )
        if not path:
            return
        self._log_file = open(path, "w", encoding="utf-8")
        names = [f"{key} {i.name}" for key, i in self.items.items() if i.name != "-"]  # A_HMI's title line
        self._log_file.write("\t".join(["Date", "Time", *names]) + "\n")
        self._log_rows = 0
        self.log_btn.configure(text=T("結束"))
        self.log_info.configure(text=T("紀錄中…"))
        self.hold.set(False)

    def _stop_logger(self):
        if self._log_file is not None:
            self._log_file.close()
            self.log_info.configure(text=T("已停止，共 {n} 筆", n=self._log_rows))
        self._log_file = None
        self.log_btn.configure(text=T("開始"))


class ChartWindow(tk.Toplevel):
    """A_HMI §4.5: one item against sample count; 從原點, 暫停／繼續, 存圖, 清除."""

    def __init__(self, page, key, name):
        super().__init__(page)
        self.page, self.key = page, key
        self.title(name)
        self.geometry("680x440")
        self.configure(background=theme.BG)
        self.data: list[float] = []
        self.paused = False
        self.origin = tk.BooleanVar(value=False)
        side = ttk.Frame(self, padding=10)
        side.pack(side="right", fill="y")
        tk.Label(side, text="— data", fg=theme.ACCENT, bg=theme.BG).pack(anchor="w")
        ttk.Checkbutton(side, text=T("從原點"), variable=self.origin, command=self._draw).pack(
            anchor="w", pady=6
        )
        self.pause_btn = ttk.Button(side, text=T("暫停"), command=self._toggle)
        self.pause_btn.pack(fill="x", pady=4)
        self.value = ttk.Label(side, text="", font=(page.app.fonts["mono"], 14))
        self.value.pack(anchor="w", pady=10)
        ttk.Button(side, text=T("清除"), command=self._clear).pack(side="bottom", fill="x", pady=4)
        ttk.Button(side, text=T("存圖"), command=self._save).pack(side="bottom", fill="x", pady=4)
        self.canvas = tk.Canvas(self, background=theme.BG, highlightthickness=0)
        self.canvas.pack(side="left", fill="both", expand=True, padx=(10, 0), pady=10)
        self.canvas.bind("<Configure>", lambda _e: self._draw())
        self.protocol("WM_DELETE_WINDOW", self._close)

    def add(self, value):
        if self.paused:
            return
        self.data.append(value)
        del self.data[:-500]
        self.value.configure(text=f"{value:.6g}" if isinstance(value, float) else str(value))
        self._draw()

    def _toggle(self):
        self.paused = not self.paused
        self.pause_btn.configure(text=T("繼續") if self.paused else T("暫停"))

    def _clear(self):
        self.data = []
        self._draw()

    def _save(self):
        path = filedialog.asksaveasfilename(
            parent=self, title=T("存圖"), defaultextension=".ps", filetypes=[("PostScript", "*.ps")]
        )
        if path:
            self.canvas.postscript(file=path, colormode="color")

    def _close(self):
        self.page.charts.pop(self.key, None)
        self.destroy()

    def _draw(self):
        c = self.canvas
        c.delete("all")
        w, h = max(c.winfo_width(), 100), max(c.winfo_height(), 100)
        left, right, top, bottom = 60, 12, 10, 26
        values = self.data or [0]
        lo, hi = min(values), max(values)
        if self.origin.get():
            lo, hi = min(0, lo), max(0, hi)
        if hi == lo:
            hi, lo = hi + 1, lo - 1
        span = hi - lo
        lo, hi = lo - span * 0.05, hi + span * 0.05
        n = max(len(self.data), 2)
        for i in range(6):
            y = top + (h - top - bottom) * i / 5
            c.create_line(left, y, w - right, y, fill=theme.GRID)
            c.create_text(left - 6, y, anchor="e", text=f"{hi - (hi - lo) * i / 5:.6g}", fill=theme.MUTED)
        for i in range(5):
            x = left + (w - left - right) * i / 4
            c.create_line(x, top, x, h - bottom, fill=theme.GRID)
            c.create_text(x, h - bottom + 13, text=str(int((n - 1) * i / 4)), fill=theme.MUTED)
        c.create_rectangle(left, top, w - right, h - bottom, outline=theme.BORDER)
        if len(self.data) >= 2:
            pts = []
            for i, v in enumerate(self.data):
                pts += [
                    left + (w - left - right) * i / (n - 1),
                    top + (h - top - bottom) * (hi - v) / (hi - lo),
                ]
            c.create_line(*pts, fill=theme.ACCENT, width=2)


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
                tags = self.tree.item(iid, "tags")
                if "io_on" in tags or "io_off" in tags:
                    self.tree.item(iid, tags=[t for t in tags if t not in ("io_on", "io_off")])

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
        An IO row also takes green (ON) or red (OFF) bold; theme.table configures those tags before link."""
        for key, r in self.rows.items():
            tags = [t for t in self.tree.item(key, "tags") if t not in ("link", "io_on", "io_off")]
            if r.state is not None and r.value is not None and self.tree.set(key, "value") != _UNKNOWN:
                tags.append("io_on" if r.state else "io_off")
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

    def _edit(self, _event):
        sel = self.tree.selection()
        r = self.rows.get(sel[0]) if sel else None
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


# --------------------------------------------------------------------------- CiA 402 (§17 over SDO)
# ESTIMATE constants: the output angle is UNVERIFIED until the drive's own units are measured (see docs/CIA402_PAGE.md)
INC_PER_MOTOR_REV = 20000  # 608Fh = 20000/1 on PJI106 (bench 2026-10-15); motor or output rev: UNKNOWN
GEAR_RATIO = 9  # MIT gear ratio 01-29/30 = 9/1
WINDOW_DEFAULT, WINDOW_MAX = 500, 50000  # inc: safety window half-width
VMAX_DEFAULT, VMAX_MAX = 1000, 10000  # inc/s
# inc/s^2. 2000 left the PV speed demand (606Bh) at 0 on PJI106 and PJI78 (bench 2026-11-11); 200000 ran PP on
# PJI78 (2026-10-19) and the PJI106 default is 500000. Why 2000 does not ramp: UNKNOWN.
ACC_DEFAULT, ACC_MAX = 200000, 1000000
POS_MIN, POS_MAX = -(1 << 31), (1 << 31) - 1  # 6064h and 607Ah are signed 32-bit
# 6071h in Basic Joint Control: 0.1 % of the rated torque (PJI106: 100 = 1 Nm); the SDK also caps it at 6072h
TORQUE_DEFAULT, TORQUE_MAX = 100, 1000
# PT panel (Basic Joint Control, Kp = Ks = 0: no damping in the drive, a free PJI106 gains about
# 1.1e6 inc/s^2 at 150; bench 2026-11-12). The window limits the speed itself: the torque fades to 0 over the
# top TQ_FADE of the limit, and above TQ_TRIP x the limit the run ends in a quick stop. A set-point stays until
# 歸零 or a stop (user 2026-11-12: the 3 s auto zero of 2026-11-11 was for testing), so this guard runs on its
# own thread for as long as the torque is on.
TQ_VMAX_DEFAULT, TQ_VMAX_MAX = 100000, 300000  # inc/s (100000 = 5 motor rev/s)
# homing guard of the window (bench 2026-11-17: a method 1 run went 191800 inc before its switch came)
HM_TIMEOUT_DEFAULT, HM_TIMEOUT_MAX = 120, 3600  # s (33/34 at vmax 1000 need up to 80 s)
HM_TRAVEL_DEFAULT, HM_TRAVEL_MAX = 200000, 10000000  # inc (PJI106: 180000 = one output turn)
TQ_FADE, TQ_TRIP = 0.5, 1.5
TQ_PERIOD = 0.005  # s between speed samples (6064h differences; 606Ch lags about 0.1 s)
PT_SLOPE = 1000  # per mille per s: the PT panel ramps 6071h itself (the drive's 6087h reads 1000)

# CiA 402 window mode list: (key, 6060h value, title, notes, hint). The window shows the one-line hint; the notes
# are in the 說明 box (user 2026-11-12: too much text; user 2026-12-07: no bench records in the window). PT goes
# out as Basic Joint Control: mode 4 gives no torque on the PJI106. Every mode is
# open (user decision 2026-11-11, #5). Bench: PJI106 node 3, 2026-11-11 (docs/ACCEPTANCE.md, step 23).
CIA402_MODES = (
    (
        "pp",
        PROFILE_POSITION,
        "PP 位置（Profile Position）",
        "馬達走到絕對位置後亮「目標到達」。加減速設得太小時馬達可能不動。",
        "輸入絕對位置，按 Move。目標必須在安全窗口內。",
    ),
    (
        "pv",
        PROFILE_VELOCITY,
        "PV 速度（Profile Velocity）",
        "馬達以設定速度持續轉動。加減速設得太小時馬達可能不轉。",
        "輸入速度，按「送出」。按「歸零」或任一紅色停止鍵才會停。",
    ),
    (
        "pt",
        BASIC_JOINT,
        "PT 力矩（斜坡）",
        "力矩以 Basic Joint Control（6060h = −1）送出，單位 ‰ 是額定力矩的千分之一，以斜坡加上去；速度接近「力矩模式速度上限」時自動減小。空載時馬達會加速，最高到速度上限；歸零後滑行停下。",
        "按「送出」後力矩以斜坡加上並維持；「歸零」只放掉力矩，不煞車。100‰ = 額定力矩的 10%。",
    ),
    (
        "hm",
        HOMING,
        "Homing 原點復歸",
        "method 37 把目前位置設為 0，馬達不轉。method 33／34 只找編碼器 Z 相（33 往負方向、34 往正方向，最多約一圈馬達），找到後把位置歸零。method 1／2／3 以 Net IO 輸入當限位與原點開關（09-xx = 26／25／27）。",
        "輸入 method，按「開始 Homing」。37 不轉；33／34 轉動找 Z 相。",
    ),
)
# read with every poll while the torque mode is enabled: torque demand, torque actual, current actual (per mille)
# and the torque limitation status.
TORQUE_READOUT = (0x6074, 0x6077, 0x6078, 0x60CC)


def estimated_output_deg(inc: int) -> float:
    """Output angle from an encoder count. UNVERIFIED: depends on the two ESTIMATE constants above."""
    return inc * 360 / (INC_PER_MOTOR_REV * GEAR_RATIO)


CIA402_LOG_FIELDS = (
    "time",
    "node",
    "event",
    "state",
    "statusword",
    "mode",
    "position",
    "target_reached",
    "center",
    "detail",
)  # column order: docs/CIA402_PAGE.md "CSV log"
CIA402_LOG_MAX = 5_000_000  # bytes; the file then moves to hmi_cia402.csv.1
_cia402_log_lock = threading.Lock()  # the Tk thread, the worker and the stop threads all append here
_cia402_log_warned = False  # the first write failure is printed to stderr; later ones are dropped silently


def cia402_log_path() -> Path:
    """$XDG_STATE_HOME/dexmart/hmi_cia402.csv, default ~/.local/state/dexmart/hmi_cia402.csv.
    Read on every call, so tests can move it."""
    base = os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state"
    return Path(base) / "dexmart" / "hmi_cia402.csv"


def _cia402_log(event, node, center, detail="", reading=None, when=None) -> None:
    """Appends one row. reading is (statusword, mode display, position) from a poll; when defaults to now.
    A write failure is printed once to stderr, then ignored: a log must never break the page or a stop."""
    global _cia402_log_warned
    row = dict.fromkeys(CIA402_LOG_FIELDS, "")
    row.update(
        time=(when or datetime.now()).isoformat(timespec="milliseconds"),
        node=node,
        event=event,
        center="" if center is None else center,
        detail=detail,
    )
    if reading is not None:
        sw, mode, pos = reading
        row.update(
            state=decode_state(sw),
            statusword=f"{sw:04X}h",
            mode=mode,
            position=pos,
            target_reached=1 if sw & (1 << 10) else 0,
        )
    try:
        path = cia402_log_path()
        with _cia402_log_lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.is_file() and path.stat().st_size > CIA402_LOG_MAX:  # keep one old file, drop the rest
                path.replace(path.with_suffix(".csv.1"))
            with open(path, "a", encoding="utf-8", newline="") as f:
                writer = csv.DictWriter(f, CIA402_LOG_FIELDS, lineterminator="\n")
                if f.tell() == 0:
                    writer.writeheader()
                writer.writerow(row)
                f.flush()
    except OSError as exc:
        if not _cia402_log_warned:
            _cia402_log_warned = True
            print(f"hmi_cia402.csv: not written ({exc}); later write errors are not shown", file=sys.stderr)


class ToolPage(ttk.Frame):
    def __init__(self, master, app):
        super().__init__(master, padding=12)
        self.app = app
        self.motor = None

    def on_connected(self, motor):
        self.motor = motor

    def on_disconnected(self):
        self.motor = None


class NoteWindow(tk.Toplevel):
    """Read-only notes: a title, then headings with their lines as a bullet list. The text wraps to the
    window, so resizing the window re-flows it. The window opens as tall as its text (up to MAX_LINES) and
    shows the scrollbar only while some text is out of view."""

    MAX_LINES = 30

    def __init__(self, master, title: str, sections):
        super().__init__(master)
        self.title(title)
        self.transient(master.winfo_toplevel())
        outer = ttk.Frame(self, padding=(18, 14))
        outer.pack(fill="both", expand=True)
        ttk.Button(outer, text=T("關閉"), command=self.destroy).pack(side="bottom", anchor="e", pady=(12, 0))
        self._header(outer)
        self.bar = bar = ttk.Scrollbar(outer, orient="vertical")
        self.text = text = tk.Text(
            outer,
            wrap="word",
            relief="flat",
            borderwidth=0,
            highlightthickness=0,
            width=60,
            height=8,
            background=theme.BG,
            cursor="arrow",
            font="TkDefaultFont",
            yscrollcommand=self._scrolled,
        )
        text.pack(side="left", fill="both", expand=True)
        bar.configure(command=text.yview)
        family = tkfont.nametofont("TkDefaultFont").actual("family")
        text.tag_configure("title", font=(family, 14, "bold"), spacing3=6)
        text.tag_configure(
            "head", font=(family, 11, "bold"), foreground=theme.SECTION_FG, spacing1=14, spacing3=6
        )
        indent = theme.em(1.6)  # the bullet sits in the margin: wrapped lines start under the first word
        text.tag_configure(
            "item", lmargin1=theme.em(0.5), lmargin2=indent, tabs=(indent,), spacing2=3, spacing3=6
        )
        self._heading = title
        self._fill(sections)
        self.update_idletasks()  # the text has its width now, so the wrapped height can be measured
        pixels = int(self.tk.call(text, "count", "-update", "-ypixels", "1.0", "end"))
        lines = -(-pixels // tkfont.nametofont("TkDefaultFont").metrics("linespace"))
        text.configure(height=min(lines, self.MAX_LINES))
        self.bind("<Escape>", lambda _e: self.destroy())
        self.minsize(theme.em(24), theme.em(14))
        theme.center(self, master.winfo_toplevel())

    def _scrolled(self, first: str, last: str) -> None:
        """The scrollbar is packed only while part of the text is out of view."""
        self.bar.set(first, last)
        if float(first) <= 0.0 and float(last) >= 1.0:
            self.bar.pack_forget()
        elif not self.bar.winfo_ismapped():
            self.bar.pack(side="right", fill="y", before=self.text)

    def _header(self, outer) -> None:
        """Widgets above the text; none here."""

    def _fill(self, sections) -> None:
        text = self.text
        text.configure(state="normal")
        text.delete("1.0", "end")
        text.insert("end", self._heading + "\n", "title")
        for head, lines in sections:
            text.insert("end", head + "\n", "head")
            for line in lines:
                text.insert("end", "•\t" + line + "\n", "item")
        text.configure(state="disabled")


def read_hweep(m) -> tuple[tuple[str, list[str]], int | None]:
    """The HWEEP section of 驅動器資料 and the page the drive showed (None when no row was read)."""
    try:
        info = m.read_hw_info()
    except SdoAbortError as exc:
        return ("HWEEP", [T("不提供") + f" ({exc.index:04X}h:{exc.sub:02X}h 0x{exc.code:08X})"]), None
    except ConfigError:
        return ("HWEEP", [T("不提供")]), None
    except PageChangedError:
        return ("HWEEP", [T("讀取中頁碼改變，請再開一次。")]), None
    except DexmartError as exc:
        return ("HWEEP", [T("讀取失敗：{e}", e=brief(exc))]), None
    return hweep_section(info), info.page


def hweep_section(info) -> tuple[str, list[str]]:
    rows = []
    for r in info.readings:
        row = f"{r.key}　{r.name}：{r.value}" if r.name else f"{r.key}：{r.value}"
        rows.append(f"{row}　{r.description}" if r.description else row)
    return T("HWEEP（第 {page} 頁）", page=info.page), rows


class DriveInfoWindow(NoteWindow):
    """驅動器資料 at access level 3, for one motor: the drive's identity, the HWEEP rows of the page the drive
    shows, and A_HMI's 進階設定 page box and Config. button. A page change writes RAM 09-17
    (Motor.select_hw_page), then asks for Configure as A_HMI does. HWEEP values stay read-only.
    App closes it on an axis switch, a driver-file change, a disconnect and a drop of the access level.
    A page change or Configure runs over several worker and Tk steps; each step checks the one condition
    flow() captured at its confirm, so none of them acts after a stop, an axis switch, a disconnect, a level
    drop or an MIT start on any axis."""

    def __init__(self, app, motor, sections, page: int | None):
        self.app, self.motor, self.shown_page = app, motor, page
        self._identity = sections[0]
        self._closed = False
        super().__init__(app, T("驅動器資料"), sections)
        self.bind("<Destroy>", self._destroyed, add="+")

    def _destroyed(self, event) -> None:
        if event.widget is self:
            self._closed = True

    def _header(self, outer) -> None:
        bar = ttk.Frame(outer)
        bar.pack(side="top", fill="x", pady=(0, 8))
        ttk.Label(bar, text=T("頁碼")).pack(side="left")
        try:
            file_max = self.motor.param_info("09-17").raw_max
        except ConfigError:
            file_max = -1
        # A_HMI 0..Total_Pages: the .mdi2 09-17 Max; a page the .ddi2 does not name reads as unnamed rows
        pages = range(file_max + 1)
        self.page = tk.StringVar(self, value=self._page_name())
        # no page read (no HWEEP on this drive): a page write would leave rows the window cannot show
        self.page_box = ttk.Combobox(
            bar,
            textvariable=self.page,
            values=[f"Page{p}" for p in pages],
            state="disabled" if self.shown_page is None else "readonly",
            width=8,
        )
        self.page_box.pack(side="left", padx=(6, 0))
        self.page_box.bind("<<ComboboxSelected>>", lambda _e: self._page_picked())
        self.configure_button = ttk.Button(bar, text="Configure", command=self._configure_clicked)
        self.configure_button.pack(side="left", padx=(12, 0))

    def flow(self, gen: int):
        """The condition every step of a page change or Configure checks, from its confirm to its last step.
        Attribute reads only, so the worker may call it. False for good once the window is destroyed."""
        app, m = self.app, self.motor
        return lambda: (
            not self._closed
            and app.stop_gen == gen
            and app.controller is not None
            and app.motor is m
            and app.access_level >= 3
            and not app.mit_active()
        )

    def _configure_clicked(self) -> None:
        ok = self.flow(self.app.stop_gen)
        self.app.configure_drive(self.motor, then=lambda: self.reread(ok), valid=ok)

    def _page_name(self) -> str:
        return "" if self.shown_page is None else f"Page{self.shown_page}"

    def _show_page(self) -> None:
        if self.winfo_exists():
            self.page.set(self._page_name())

    def _page_picked(self) -> None:
        page = int(self.page.get()[4:])
        if page == self.shown_page:
            return
        app, m, title = self.app, self.motor, T("驅動器資料")
        gen = app.stop_gen
        ok = self.flow(gen)
        if (
            app.refuse_modal_while_mit(title)
            or app.refuse_while_controlled(title, m, mit_only=True)
            or not app.confirm(title, T("切換到第 {p} 頁：寫入 RAM 09-17 = {p}。繼續？", p=page))
            or not app.still_free_after_confirm(title, m, gen, mit_only=True)
            or not ok()
        ):
            self._show_page()
            return
        app.run(
            lambda: m.select_hw_page(page, stop=lambda: not ok()) if ok() else None,
            lambda info: self._page_selected(info, ok),
            title,
            on_error=lambda exc: self._page_failed(page, exc),
        )

    def _page_selected(self, info, ok) -> None:
        self.app.pages["monitor"].follow_page(self.motor)
        if info is None:
            self._show_page()
            return
        if not self.winfo_exists():
            return
        self._show(hweep_section(info), info.page)
        # a box opened inside the worker's done callback would hold its queue
        self.app.after(0, lambda: self._offer_configure(ok))

    def _page_failed(self, page: int, exc) -> None:
        self.app.pages["monitor"].follow_page(self.motor)
        if not self.winfo_exists():
            return
        if self.motor.dynamic_page == page:  # written, rows not read
            self._show(("HWEEP", [T("讀取失敗：{e}", e=brief(exc))]), page)
        else:
            self._show_page()

    def _offer_configure(self, ok) -> None:
        if self.winfo_exists() and ok():
            question = T("需要傳送 Configure 指令，資料才會對應正確。現在送出 Configure？")
            self.app.configure_drive(self.motor, question=question, then=lambda: self.reread(ok), valid=ok)

    def reread(self, ok) -> None:
        m = self.motor
        if self.winfo_exists() and ok():
            self.app.run(lambda: read_hweep(m) if ok() else None, self._reread_done, T("驅動器資料"))

    def _reread_done(self, result) -> None:
        if result is not None and self.winfo_exists():
            self._show(*result)

    def _show(self, section, page: int | None) -> None:
        self._fill([self._identity, section])
        if page is not None:
            self.shown_page = page
        self._show_page()


def _sentences(text: str) -> list[str]:
    """A note cut into its sentences (full stop of either script), one bullet each."""
    return [part.strip() for part in re.split(r"(?<=。)|(?<=[a-z)]\.)\s+(?=[A-Z])", text) if part.strip()]


class Cia402Page(ToolPage):
    """CiA 402 tool window for the current axis, over SDO. Modes are listed on the left (CIA402_MODES).
    While the window is shown and connected, the drive state is read about every
    0.2 s. Halt, Quick stop and Disable Voltage run on a side thread, not the Worker queue (as the app's emergency
    stop does). Enable and Move check app.stop_gen, so a stop that lands first makes them refuse to run.
    Enable records the actual position as the safety window center; Move stays within center +/- N inc.
    The center is cleared when Enable starts and by Disable Voltage, so a failed Enable leaves no window."""

    POLL_MS = 200

    def __init__(self, master, app):
        super().__init__(master, app)
        # set on the worker at the end of a successful Enable; cleared when Enable starts and by Disable Voltage
        self.center: int | None = None
        self._busy = False  # an Enable or Move is queued or running
        self._od_writes = 0
        self._pending = False
        self._job = None
        self._backoff = 0
        self._stop_error = None  # (what, exc) from a stop thread; _tick shows it on the Tk thread
        self._pos = None  # last position shown (None: dashes); the offset estimate is computed from it
        self.torque_cap: int | None = None  # |6071h| allowed in this window, set by a PT Enable
        self.tq_vmax: int | None = None  # speed limit of a torque run (inc/s), set by a PT Enable
        self._info = None  # the 說明 window, one at a time
        self._tq_target = 0  # 6071h asked for (Tk thread writes, the guard thread reads); 0 ends the guard
        self._hm_methods = None  # 60E3h of the enabled drive, read by Enable in Homing (None: not read)
        self._hm_zero = 0  # 6099h sub 2 that Enable set (inc/s); 0: not set
        # a homing run the poll watches: (motor, start time, start position, timeout s, travel inc), else None
        self._hm_run = None
        self._tq_running = False  # a guard thread is alive and will see a new target (under _tq_lock)
        self._tq_lock = threading.Lock()
        self.inputs: dict[str, ttk.Entry] = {}  # the set-point entry of each mode panel but PP (self.target)
        # ttk.Entry and ttk.Label widgets only: this page holds no tk.StringVar (read on the worker would be unsafe)
        self.readout: dict[str, ttk.Label] = {}

        self.visible = False  # set by Cia402Window: the drive is read only while the window is shown
        self.mode_key = "pp"

        bar = ttk.Frame(self)
        bar.pack(fill="x")
        stops = ttk.Frame(bar)
        stops.pack(side="right")  # packed first: a narrow window cuts the other buttons, never the stops
        ttk.Button(bar, text=T("Prepare"), command=self.do_prepare).pack(side="left")
        self.enable_btn = ttk.Button(bar, text=T("Enable"), style="Accent.TButton", command=self.do_enable)
        self.enable_btn.pack(side="left", padx=6)
        ttk.Button(bar, text=T("Fault reset"), command=self.do_fault_reset).pack(side="left")
        for text, cmd in (
            (T("Halt"), self.do_halt),
            (T("Quick stop"), self.do_quick_stop),
            (T("Disable Voltage"), self.do_disable_voltage),
            ("■ " + T("緊急停止 (Esc)"), app.emergency_stop),
        ):
            tk.Button(
                stops,
                text=text,
                command=cmd,
                fg=theme.ON_ACCENT,
                bg=theme.STOP_BG,
                activebackground=theme.STOP_BG,
                activeforeground=theme.ON_ACCENT,
                font=("TkHeadingFont", 11),
                padx=10,
                pady=3,
            ).pack(side="left", padx=(6, 0))

        body = ttk.Frame(self)
        body.pack(fill="both", expand=True, pady=(10, 0))

        modes = ttk.LabelFrame(body, text=T("模式"), padding=8)
        modes.pack(side="left", fill="y")
        self.mode_buttons: dict[str, ttk.Button] = {}
        for key, _number, title, *_ in CIA402_MODES:
            b = ttk.Button(modes, text=T(title), width=24, command=lambda k=key: self.pick_mode(k))
            b.pack(fill="x", pady=(0, 4))
            self.mode_buttons[key] = b

        status = ttk.LabelFrame(body, text=T("驅動器狀態"), padding=10)
        status.pack(side="right", fill="y")
        rows = (
            ("state", T("狀態")),
            ("sw", T("Statusword（6041h）")),
            ("mode", T("Mode display（6061h）")),
            ("pos", T("位置（6064h）")),
            ("deg", T("估算輸出角度")),
            ("reached", T("目標到達（6041h bit 10）")),
            ("homing", T("Homing 狀態")),
            ("torque", T("力矩（‰）：命令 6074h／實際 6077h／電流 6078h")),
            ("emcy", T("最後 EMCY")),
        )
        for r, (key, label) in enumerate(rows):
            ttk.Label(status, text=label, style="Muted.TLabel").grid(row=2 * r, column=0, sticky="w")
            value = ttk.Label(status, text="—", font=(app.fonts["mono"], 11))
            value.grid(row=2 * r + 1, column=0, sticky="w", pady=(0, 6))
            self.readout[key] = value

        center = ttk.Frame(body, padding=(12, 0))
        center.pack(side="left", fill="both", expand=True)
        head = ttk.Frame(center)
        head.pack(fill="x")
        self.mode_title = ttk.Label(head, text="", font=("TkHeadingFont", 13))
        self.mode_title.pack(side="left")
        ttk.Button(head, text=T("模式說明"), command=self.do_info).pack(side="right")
        area = ttk.Frame(center)
        area.pack(fill="x")
        self.panels: dict[str, ttk.Frame] = {}
        for key, *_, hint in CIA402_MODES:
            self.panels[key] = self._mode_panel(area, key, hint)
        self._limits_panel(center)
        self.pick_mode("pp")

    def _mode_panel(self, parent, key, hint) -> ttk.Frame:
        """One frame per mode, shown by pick_mode: the set-point row and one line on how to use it."""
        panel = ttk.Frame(parent)
        rows = {
            "pp": (T("移動（絕對位置，inc）"), T("目標位置 (inc)"), ((T("Move"), self.do_move),)),
            "hm": (T("原點復歸"), T("Homing method（6098h）"), ((T("開始 Homing"), self.do_homing),)),
        }
        for k, frame_title, label in (
            ("pv", T("目標速度（60FFh）"), T("目標速度 (inc/s)")),
            ("pt", T("目標力矩（6071h）"), T("目標力矩 (‰)")),
        ):
            rows[k] = (
                frame_title,
                label,
                ((T("送出"), self.do_setpoint), (T("歸零"), lambda: self.do_setpoint(zero=True))),
            )
        frame_title, label, buttons = rows[key]
        box = ttk.LabelFrame(panel, text=frame_title, padding=10)
        box.pack(fill="x", pady=(10, 0))
        ttk.Label(box, text=label, width=22).grid(row=0, column=0, sticky="w")
        entry = ttk.Entry(box, width=12)
        entry.grid(row=0, column=1, sticky="w", padx=8)
        for col, (text, cmd) in enumerate(buttons, start=2):
            style = "Accent.TButton" if col == 2 else "TButton"
            ttk.Button(box, text=text, style=style, command=cmd).grid(row=0, column=col, padx=(0, 6))
        if key == "pp":
            self.target = entry
            self.target_deg = ttk.Label(box, text="", style="Muted.TLabel")
            self.target_deg.grid(row=1, column=0, columnspan=4, sticky="w", pady=(4, 0))
        else:
            self.inputs[key] = entry
            if key == "hm":
                entry.insert(0, "37")
        ttk.Label(panel, text=T(hint), style="Muted.TLabel", wraplength=theme.em(37), justify="left").pack(
            anchor="w", pady=(6, 0)
        )
        return panel

    def _limits_panel(self, parent) -> None:
        """Applied by Enable. pick_mode shows only the rows the mode uses; the range stands next to each field."""
        limits = ttk.LabelFrame(parent, text=T("限制（Enable 時套用）"), padding=10)
        limits.pack(fill="x", pady=(10, 0))
        self.window_inc = ttk.Entry(limits, width=10)
        self.vmax_inc = ttk.Entry(limits, width=10)
        self.acc_inc = ttk.Entry(limits, width=10)
        self.torque_pm = ttk.Entry(limits, width=10)
        self.tq_vmax_inc = ttk.Entry(limits, width=10)
        self.hm_timeout_s = ttk.Entry(limits, width=10)
        self.hm_travel_inc = ttk.Entry(limits, width=10)
        self._limit_rows = []  # (widgets of one row, the modes that use it)
        for r, (label, entry, default, top, modes) in enumerate(
            (
                (T("安全窗口 ±N (inc)"), self.window_inc, WINDOW_DEFAULT, WINDOW_MAX, ("pp",)),
                (T("速度上限 vmax (inc/s)"), self.vmax_inc, VMAX_DEFAULT, VMAX_MAX, ("pp", "pv", "hm")),
                (T("加減速 (inc/s²)"), self.acc_inc, ACC_DEFAULT, ACC_MAX, ("pp", "pv")),
                (T("力矩上限 (‰)"), self.torque_pm, TORQUE_DEFAULT, TORQUE_MAX, ("pt",)),
                (T("力矩模式速度上限 (inc/s)"), self.tq_vmax_inc, TQ_VMAX_DEFAULT, TQ_VMAX_MAX, ("pt",)),
                (T("Homing 逾時 (秒)"), self.hm_timeout_s, HM_TIMEOUT_DEFAULT, HM_TIMEOUT_MAX, ("hm",)),
                (T("Homing 行程上限 (inc)"), self.hm_travel_inc, HM_TRAVEL_DEFAULT, HM_TRAVEL_MAX, ("hm",)),
            )
        ):
            name = ttk.Label(limits, text=label, width=22)
            name.grid(row=r, column=0, sticky="w", pady=2)
            entry.insert(0, str(default))
            entry.grid(row=r, column=1, sticky="w", padx=8)
            span = ttk.Label(limits, text=f"1～{top}", style="Muted.TLabel")
            span.grid(row=r, column=2, sticky="w")
            self._limit_rows.append(((name, entry, span), modes))
        self.center_text = ttk.Label(limits, text="", style="Muted.TLabel")
        self.center_text.grid(row=7, column=0, columnspan=3, sticky="w", pady=(6, 0))

    def do_info(self) -> None:
        """Notes on the shown mode and what to know before using it, kept out of the window itself."""
        key = self.mode_key
        _key, number, title, record, _hint = next(m for m in CIA402_MODES if m[0] == key)
        notes = []
        if key == "pp":
            notes += [
                T("只支援絕對位置移動，不支援相對移動。"),
                T("Enable 時把目前位置記為安全窗口中心，之後只能移到中心 ± N inc 之內。"),
            ]
        if key in ("pv", "pt"):
            notes.append(T("目標會一直維持，直到按「歸零」或任一紅色停止鍵。"))
        if key == "pt":
            notes += [
                T(
                    "速度到「力矩模式速度上限」的一半開始減力矩，到上限時力矩為 0；超過 1.5 倍時歸零並送 Quick stop。"
                ),
                T("限速由本程式執行：程式關閉或 CAN 斷線時，驅動器會保持最後的力矩。"),
                T("力矩模式不保持位置：Enable 後軸可以自由轉動；「歸零」只放掉力矩，不煞車，有負載會落下。"),
                T("Enable 時 Kp／Ks（參數 07-21、07-22）必須是 0，否則拒絕。"),
            ]
        notes += [
            T("限制欄位超出範圍會拒絕，不會自動截斷。"),
            T("Halt 後驅動器仍是 operation enabled：要先按 Disable Voltage，才能再 Enable。"),
            T(
                "估算輸出角度以 {inc} inc/馬達圈、減速比 {gear} 計算，僅供參考。",
                inc=INC_PER_MOTOR_REV,
                gear=GEAR_RATIO,
            ),
        ]
        if self._info is not None and self._info.winfo_exists():
            self._info.destroy()
        self._info = NoteWindow(
            self,
            f"{T(title)}　6060h = {number}",
            ((T("說明"), _sentences(T(record))), (T("注意事項"), notes)),
        )

    def pick_mode(self, key: str) -> None:
        """Shows one mode's panel. Refused while the drive may be energized: the mode is set by Enable."""
        if key != self.mode_key and (self._busy or (self.active() and not self.app.unrestricted)):
            return self._warn(T("CiA 402 仍啟用或有指令未完成，請先按 Disable Voltage 再切換模式。"))
        self.mode_key = key
        for k, panel in self.panels.items():
            panel.pack_forget()
            self.mode_buttons[k].configure(style="Accent.TButton" if k == key else "TButton")
        _key, number, title, *_ = next(m for m in CIA402_MODES if m[0] == key)
        self.panels[key].pack(fill="both", expand=True)
        for widgets, modes in self._limit_rows:
            for w in widgets:
                w.grid() if key in modes else w.grid_remove()
        self.mode_title.configure(text=f"{T(title)}　6060h = {number}")
        if self.visible:  # another panel may need more room
            theme.keep_content_size(self.winfo_toplevel())

    def shown(self) -> bool:
        return self.visible

    # connection: App.select_axis and the connect/disconnect paths call these like every other page
    def on_connected(self, motor):
        super().on_connected(motor)
        self.center = None
        self._backoff = 0
        self._set_center_text()
        self._show(motor)
        if self._job is None:
            self._tick()

    def on_disconnected(self):
        self._report_stop_error()  # a stop that failed just before the disconnect is still shown
        if self._job is not None:
            self.after_cancel(self._job)
            self._job = None
        self._tq_target = 0
        super().on_disconnected()
        self.center = None
        self._set_center_text()
        self._show(None)

    def active(self) -> bool:
        if self._busy or self._od_writes:
            return True
        return self.motor is not None and self.motor.cia402().enabled

    def hold_for_od_write(self):
        self._od_writes += 1

        def release(_result=None):
            self._od_writes -= 1

        return release

    # polling: no SDO read while the tab is hidden or the motor is gone
    def _tick(self):
        self._job = None
        self._report_stop_error()
        if self.motor is None:
            return
        self._show_target_deg()  # refreshed on the tick (no Tk trace callback on the target entry)
        self._show_deg()  # the offset estimate too, so a new Enable or Disable Voltage shows within one tick
        if self.shown() and not self._pending:
            self._poll()
        self._job = self.after(self.POLL_MS * (1 + self._backoff), self._tick)

    def _report_stop_error(self):
        """A failed stop is shown as a box: a status-bar note would be overwritten by the next poll (about 0.2 s)."""
        if self._stop_error is not None:
            what, exc = self._stop_error
            self._stop_error = None
            messagebox.showerror(T("CiA 402"), T("{what} 失敗：{e}", what=what, e=describe(exc)), parent=self)

    def _poll(self):
        m = self.motor
        self._pending = True

        def read():
            at = time.monotonic()  # the homing guard skips a reading taken before its run started
            c = m.cia402()
            sw, mode, pos = c.statusword(), c.mode_display(), c.position()
            torque = None
            if mode in (PROFILE_TORQUE, BASIC_JOINT) and decode_state(sw) == "operation_enabled":
                try:
                    torque = tuple(c.read_object(index) for index in TORQUE_READOUT)
                except (SdoAbortError, SdoProtocolError):
                    pass  # an object this drive lacks or sizes differently: the row stays empty, the poll goes on
            return sw, mode, pos, torque, at

        def done(result):
            self._pending = False
            if isinstance(result, JobCancelled) or self.motor is not m:
                return
            if isinstance(result, BaseException):
                self._backoff = min(self._backoff + 1, 5)  # keep trying, slower (as MonitorPage)
                _cia402_log(
                    "poll_error", m.node, self.center, detail=f"error: {type(result).__name__}: {result}"
                )
                return
            self._backoff = 0
            self._show(m, *result[:4])
            self._homing_guard(m, result[0], result[2], result[4])
            torque = result[3]
            detail = "" if torque is None else "tq demand={} actual={} current={} lim={:02X}h".format(*torque)
            _cia402_log("poll", m.node, self.center, detail=detail, reading=result[:3])

        self.app.worker.submit(read, done, done)

    def _homing_guard(self, m, sw: int, pos: int, at: float) -> None:
        """Quick stop when a homing run takes too long or travels too far (Tk thread, from the poll, so only
        while the window is shown). The travel is not compared once the drive reports the home: 6064h then
        counts from the new zero (bench 2026-11-16)."""
        run = self._hm_run
        if run is None or run[0] is not m or at < run[1]:  # a reading from before the start says nothing
            return
        _m, t0, p0, timeout, travel = run
        status = homing_status(sw)
        if decode_state(sw) != "operation_enabled" or status in ("attained", "error_moving", "error_stopped"):
            self._hm_run = None  # done, failed, or the drive is no longer enabled
            return
        if time.monotonic() - t0 > timeout:
            why = T("Homing 超過 {s} 秒沒有完成：已送出 Quick stop。", s=timeout)
        elif status != "attained_target_not_reached" and abs(pos - p0) > travel:
            why = T("Homing 走了超過 {n} inc 沒有完成：已送出 Quick stop。", n=travel)
        else:
            return
        self.do_quick_stop()  # clears _hm_run
        # ponytail: a box opened inside a worker callback holds Worker._pump (no poll, no result) until it
        # closes; after() keeps this one out of the callback. Other error boxes from done callbacks still do.
        self.after(0, self._warn, why)

    def _show(self, m, sw=None, mode=None, pos=None, torque=None):
        """Dashes unless a reading is given. The last EMCY is read here on the Tk thread (no SDO)."""
        r = self.readout
        self._pos = pos
        if sw is None:
            for label in r.values():
                label.configure(text="—")
        else:
            r["state"].configure(text=decode_state(sw))
            r["sw"].configure(text=f"{sw:04X}h")
            r["mode"].configure(text=f"{mode} ({MODES.get(mode, '—')})")
            r["pos"].configure(text=f"{pos} inc")
            r["reached"].configure(text=T("是") if sw & (1 << 10) else T("否"))
            r["homing"].configure(text=homing_status(sw) if mode == HOMING else "—")
            r["torque"].configure(
                text="—" if torque is None else "{} / {} / {}　60CCh = {:02X}h".format(*torque)
            )
        self._show_deg()
        emcy = m.last_emcy if m is not None else None
        r["emcy"].configure(text=f"{emcy.error_code:04X}h" if emcy is not None else T("無"))

    def _offset_text(self, inc: int) -> str:
        """inc from the safety-window center, with its output-angle estimate (UNVERIFIED).
        "—" while no center is set."""
        if self.center is None:
            return "—"
        off = inc - self.center
        return T(
            "相對中心 {x} inc ≈ {y}°（估算值，僅供參考）",
            x=f"{off:+d}",
            y=f"{estimated_output_deg(off):+.2f}",
        )

    def _show_deg(self):
        self.readout["deg"].configure(text="—" if self._pos is None else self._offset_text(self._pos))
        # this text gets long once a center is set and widens the status column: grow the window with it, or
        # the set-point row loses its last button (bench 2026-11-12: 歸零 was cut off after Enable)
        top = self.winfo_toplevel()
        if self.visible and top.winfo_reqwidth() > top.winfo_width():
            theme.keep_content_size(top)

    def _show_target_deg(self):
        try:
            target = int(self.target.get())
        except ValueError:
            self.target_deg.configure(text="")
            return
        self.target_deg.configure(text=self._offset_text(target))

    def _set_center_text(self):
        if self.center is None:
            self.center_text.configure(text=T("尚未 Enable：沒有安全窗口中心"))
        else:
            self.center_text.configure(text=T("安全窗口中心 {c} inc（Enable 時記錄）", c=self.center))

    def _warn(self, text: str) -> None:
        log.info("cia402 warning", text=text)  # a box hidden behind another window still leaves a trace
        self.app.warn(T("CiA 402"), text, parent=self)

    def _error(self, title: str, exc: BaseException) -> None:
        messagebox.showerror(title, describe(exc), parent=self)

    def _logged(self, event: str, m, start: str, fn):
        """Worker job wrapper: logs start when the job begins, then ok or error. The error is re-raised, so
        the page's own callbacks still show it. A queued job dropped by the emergency stop logs nothing."""

        def job():
            _cia402_log(event, m.node, self.center, detail=start)
            try:
                result = fn()
            except Exception as exc:
                _cia402_log(event, m.node, self.center, detail=f"error: {type(exc).__name__}: {exc}")
                log.info(f"cia402 {event}", node=m.node, detail=start, error=f"{type(exc).__name__}: {exc}")
                raise
            _cia402_log(event, m.node, self.center, detail="ok")
            log.info(f"cia402 {event}", node=m.node, detail=start, ok=True)
            return result

        return job

    # Prepare and Fault reset: Worker jobs, no motion
    def do_prepare(self):
        m = self.app.require_motor()
        if m is None:
            return
        self.app.run(
            self._logged("prepare", m, "start", m.cia402().prepare),
            lambda state: self.app.note(T("CiA 402 已 Prepare：{s}", s=state), theme.OK),
            T("Prepare"),
        )

    def do_fault_reset(self):
        """Fault reset cannot energize the drive (it lands in switch on disabled): no confirmation."""
        m = self.app.require_motor()
        if m is None:
            return
        if not m.cia402().prepared:  # bench 2026-11-16: the SDK's "call prepare() first" reached the operator
            return self._warn(T("請先 Prepare"))
        self.app.run(
            self._logged("fault_reset", m, "start", m.cia402().fault_reset),
            lambda _r: self.app.note(T("已送出 {what}", what=T("Fault reset")), theme.OK),
            T("Fault reset"),
        )

    def do_enable(self):
        """Walk shutdown -> switch on -> enable operation in the chosen mode, with that mode's setup first.
        Confirmed. The window center is recorded here, on the worker, at the end of a successful walk."""
        m = self.app.require_motor()
        if m is None:
            return
        c = m.cia402()
        if self._busy:
            return self._warn(T("上一個 CiA 402 指令還沒完成，請稍候。"))
        free = self.app.unrestricted
        if c.enabled and (self._hm_run or not free):  # this Enable ends the homing watch: never during a run
            return self._warn(T("CiA 402 仍啟用：請先按 Disable Voltage。"))
        if not c.prepared:
            return self._warn(T("請先 Prepare"))
        if self.app.refuse_beside_minimaster(T("CiA 402 Enable")):
            return
        key = self.mode_key
        _key, number, title, *_ = next(x for x in CIA402_MODES if x[0] == key)
        try:
            # only the fields this mode applies are checked: a blank unused field never blocks an Enable
            vmax = (
                int_in(self.tq_vmax_inc.get(), 1, TQ_VMAX_MAX, T("力矩模式速度上限 (inc/s)"), free=free)
                if key == "pt"
                else int_in(self.vmax_inc.get(), 1, VMAX_MAX, T("速度上限 vmax (inc/s)"), free=free)
            )
            acc = (
                int_in(self.acc_inc.get(), 1, ACC_MAX, T("加減速 (inc/s²)"), free=free)
                if key in ("pp", "pv")
                else None
            )
            torque = (
                int_in(self.torque_pm.get(), 1, TORQUE_MAX, T("力矩上限 (‰)"), free=free)
                if key == "pt"
                else None
            )
        except ValueError as exc:
            return self._warn(str(exc))
        gen = self.app.stop_gen
        if not self.app.confirm(
            T("CiA 402 Enable"),
            T(
                "馬達會激磁並可能出力，請確認軸周圍淨空。\n\nCiA 402 Enable：模式 {mode}（{n}）\n{limits}。\n目前位置會成為安全窗口中心。",
                mode=T(title),
                n=number,
                limits=self._limits_text(key, vmax, acc, torque),
            ),
            m,
        ) or not self.app.still_free_after_confirm(T("CiA 402 Enable"), m, gen):
            return
        if self.app.refuse_beside_minimaster(T("CiA 402 Enable")):
            return
        self._busy = True
        self.app.minimaster.hand_back_cia402(m.node)

        self._hm_run = None  # a homing watch never outlives its Enable

        def job():
            self.center = None  # the old window is void from here on: a failed walk must not keep it
            self._tq_target = 0  # a guard left from the last Enable ends before this one
            self.torque_cap = self.tq_vmax = None

            def check():  # a stop that landed first (or during the walk) ends the Enable
                if self.app.stop_gen != gen:
                    raise SafetyError(T("已按停止：CiA 402 沒有 Enable。"))

            try:
                check()
                cap = None
                if key == "pt":  # read before anything is written: no cap, no Enable
                    limit, limited = c.torque_limit(), not self.app.unrestricted
                    if limit is None and limited:
                        raise SafetyError(
                            T("驅動器的 6072h（最大扭矩）是 0 或讀不到：沒有力矩上限，不能 Enable PT。")
                        )
                    cap = torque if limit is None else min(torque, limit)
                    # the speed limit of these modes lives in this program: without the drive's own CAN
                    # timeout a crash or a pulled cable leaves the last torque on (bench 2026-11-16: with
                    # 05-23 = 500 the drive faults 0.5 s after the last frame). RAM only says it was written:
                    # whether Configure applied it cannot be read
                    if limited and m.read_raw("05-23", "ram") == 0:
                        raise SafetyError(
                            T(
                                "05-23（CAN 通訊逾時）是 0：程式關閉或 CAN 斷線時驅動器會保持最後的力矩。請把 05-23 設成非 0（例如 500）並按 Configure，再 Enable PT。"
                            )
                        )
                else:  # PT has no velocity set-point: its vmax is the window's own speed limit
                    c.set_velocity_limit(vmax)
                c.set_mode(number, confirm=True)
                check()
                if key == "pp":
                    c.set_profile(velocity=vmax, acceleration=acc, deceleration=acc, confirm=True)
                elif key == "pv":
                    c.set_profile(acceleration=acc, deceleration=acc, confirm=True)
                elif key == "hm":
                    c.set_homing_speeds(vmax, max(1, vmax // 4), confirm=True)
                    self._hm_zero = max(1, vmax // 4)
                    try:  # do_homing refuses a method the drive does not list
                        self._hm_methods = c.homing_methods()
                    except SdoAbortError:  # a firmware without 60E3h: the drive decides
                        self._hm_methods = None
                check()
                c.enable_operation(confirm=True, stop=check)
                pos = c.position()
                check()
                self.torque_cap = cap
                self.tq_vmax = vmax if cap is not None else None
                self.center = pos  # set on the worker so a Move queued right behind sees the new center
                return pos
            finally:  # a stop during the job is undone even when the walk raised, as MitPage.enable does
                if self.app.stop_gen != gen:
                    c.disable_voltage()

        def done(result):
            self._busy = False
            if isinstance(result, JobCancelled):
                return  # dropped by the emergency stop, which already sent the stops
            if isinstance(result, BaseException):
                self._error(T("CiA 402 Enable"), result)
            else:
                self.app.note(T("CiA 402 已 Enable：安全窗口中心 {c} inc", c=result), theme.OK)
            self._set_center_text()

        detail = f"start mode={number} vmax={vmax} acc={acc} torque={torque}"
        self.app.worker.submit(self._logged("enable", m, detail, job), done, done)

    @staticmethod
    def _limits_text(key: str, vmax: int, acc: int, torque: int) -> str:
        """Only the limits Enable applies in this mode."""
        if key == "pt":
            return (
                T("力矩上限 {t}‰（1‰ = 額定力矩的 0.1%）；速度上限 {v} inc/s；Kp = Ks = 0", t=torque, v=vmax)
                + "\n"
                + T("力矩模式不保持位置：Enable 後軸可以自由轉動，有負載會落下")
            )
        parts = [T("速度上限 {v} inc/s", v=vmax)]
        if key in ("pp", "pv"):
            parts.append(T("加減速 {a} inc/s²", a=acc))
        else:
            parts.append(T("Homing 速度 {s}／{z} inc/s", s=vmax, z=max(1, vmax // 4)))
        return "；".join(parts)

    def _submit(
        self,
        m,
        event: str,
        detail: str,
        title: str,
        fn,
        ok_text: str,
        *,
        zero=False,
        setpoint=False,
    ) -> None:
        """Worker job for a set-point: refused if a stop landed since the click; fn gets a stopped() check.
        A zero is never refused here: stop_gen also counts stops that are not CiA 402 stops (MIT Disable), and
        the SDK refuses the write by itself after a CiA 402 stop. A velocity or torque set-point that fails
        (setpoint=True) ends in a quick stop when no stop is in effect: its write may have reached the drive,
        or the zero did not, and nothing else would bring the target back to 0."""
        gen = self.app.stop_gen
        self._busy = True

        def job():
            if self.app.stop_gen != gen and not zero:
                raise SafetyError(T("已按停止：未送出。"))
            return fn(lambda: self.app.stop_gen != gen)

        def done(result):
            self._busy = False
            if isinstance(result, JobCancelled):
                return
            if isinstance(result, BaseException):
                c = m.cia402()
                if setpoint and c.enabled and not c.stopped:
                    self.do_quick_stop()  # before the dialog: it blocks until the operator answers
                    self.app.note(T("目標沒有送達：已送出 Quick stop"), theme.DANGER)
                # after(): a box inside this callback would hold Worker._pump, and with it the poll and the
                # homing guard of a run whose start word may have gone out
                self.after(0, self._error, title, result)
            else:
                self.app.note(ok_text, theme.OK)

        self.app.worker.submit(self._logged(event, m, detail, job), done, done)

    def _enabled_motor(self, *, zero: bool = False):
        """The motor when a set-point may be sent now; None after showing why not. A zero is never held back by
        a set-point still on its way: it is queued behind it."""
        m = self.app.require_motor()
        if m is None:
            return None
        if self._busy and not zero:
            return self._warn(T("上一個 CiA 402 指令還沒完成，請稍候。"))
        if not m.cia402().enabled:
            return self._warn(T("請先 Enable"))
        return m

    def _beside_minimaster(self) -> bool:
        return self.app.refuse_beside_minimaster(T("CiA 402"), box=False)

    def do_setpoint(self, zero: bool = False):
        """PV 60FFh or PT 6071h, within the caps applied at Enable. The set-point stays until 歸零 or a
        stop. Zero is sent without asking."""
        key = self.mode_key
        m = self._enabled_motor(zero=zero)
        if m is None:
            return
        c = m.cia402()
        torque = key == "pt"
        name = T("目標力矩 (‰)") if torque else T("目標速度 (inc/s)")
        cap = self.torque_cap if torque else c.max_velocity
        if cap is None:
            return self._warn(T("請先 Enable"))
        try:
            value = 0 if zero else int_in(self.inputs[key].get(), -cap, cap, name)
        except ValueError as exc:
            return self._warn(str(exc))
        unit = "‰" if torque else " inc/s"
        if torque and value and c.stopped:  # the guard would end at once and the note would still say sent
            return self._warn(T("已送過停止：請先按 Disable Voltage 再 Enable，才能送出力矩。"))
        if value and (
            self._beside_minimaster()
            or not self.app.confirm(
                T("CiA 402"),
                T(
                    "送出{name} = {v}{u}？\n會一直維持，直到按「歸零」或任一紅色停止鍵。\n請確認軸周圍淨空。",
                    name=name,
                    v=value,
                    u=unit,
                ),
            )
            or self._beside_minimaster()
        ):
            return
        ok_text = T("已送出{name} = {v}{u}", name=name, v=value, u=unit)
        if torque:
            with self._tq_lock:  # the guard follows the target; 0 ends it, and it writes 6071h = 0
                self._tq_target = value
                start = bool(value) and not self._tq_running
                self._tq_running = self._tq_running or start
            if value:
                vmax, slope = self.tq_vmax, PT_SLOPE
                _cia402_log("torque", m.node, self.center, detail=f"start {value} vmax={vmax} slope={slope}")
                log.info("cia402 torque", node=m.node, target=value, vmax=vmax, slope=slope)
                if start:
                    threading.Thread(
                        target=self._torque_guard, args=(m, c, vmax, slope, self.app.stop_gen), daemon=True
                    ).start()
                return self.app.note(ok_text, theme.OK)

        def zero_torque(_value, confirm):
            try:
                c.zero_torque()
            except Exception:
                if c.enabled:  # also after a Halt: 6071h may still hold the torque, and Halt does not brake
                    c.disable_voltage()
                raise

        send = zero_torque if torque else c.set_velocity
        self._submit(
            m,
            "torque" if torque else "velocity",
            f"start {value}",
            T("CiA 402"),
            lambda _stopped: send(value, confirm=True),
            ok_text,
            zero=not value,
            setpoint=True,
        )

    def _torque_guard(self, m, c, vmax: int, slope: int, gen: int) -> None:
        """Daemon thread, alive while a PT torque is on (not the worker: the polls go on beside it).
        6071h = 0 is written however it ends (Halt keeps operation enabled and does not brake in mode -1:
        bench 2026-11-12). A failure also sends a quick stop, or Disable Voltage when that 0 could not be
        written (a stop may already be in effect then, and the SDK blocks later writes), and _tick shows a box."""

        def stopped():
            return self.app.stop_gen != gen

        try:
            while True:
                self._torque_loop(m, c, vmax, slope, stopped)
                c.zero_torque()
                with self._tq_lock:  # a target set while that zero went out starts the loop again
                    if not self._tq_target or stopped() or c.stopped:
                        self._tq_running = False
                        break
            _cia402_log("torque", m.node, self.center, detail="ended, 6071h = 0")
        except SessionClosedError:  # disconnecting: Controller.close() has sent Disable Voltage
            with self._tq_lock:
                self._tq_running = False
        except Exception as exc:
            stop = "quick_stop"
            try:
                c.zero_torque()
            except Exception as zero_exc:
                stop = "disable_voltage"  # 6071h may still hold the torque: cut the power stage
                log.info(
                    "cia402 torque zero failed", node=m.node, error=f"{type(zero_exc).__name__}: {zero_exc}"
                )
            if c.enabled and (stop == "disable_voltage" or not c.stopped):
                try:
                    getattr(c, stop)()
                except Exception as stop_exc:
                    log.info(
                        f"cia402 {stop} failed", node=m.node, error=f"{type(stop_exc).__name__}: {stop_exc}"
                    )
            _cia402_log("torque", m.node, self.center, detail=f"error: {type(exc).__name__}: {exc}; {stop}")
            log.info("cia402 torque", node=m.node, error=f"{type(exc).__name__}: {exc}", stop=stop)
            self._stop_error = (T("目標力矩 (‰)"), exc)
            with self._tq_lock:
                self._tq_running = False

    def _torque_loop(self, m, c, vmax: int, slope: int, stopped) -> None:
        """Follows self._tq_target until it is 0 or a stop is sent. 6071h goes to the target (at `slope`
        per mille/s) and is scaled down to 0 over the top TQ_FADE of `vmax` as the speed (6064h differences)
        nears it, so what is sent is always between 0 and the target. Above TQ_TRIP x vmax it raises."""
        sent, goal = 0, 0.0
        last_pos = c.position()
        last_t = log_at = (
            time.monotonic()
        )  # taken after the read: a wait for the SDO lock is not counted twice
        while not (stopped() or c.stopped):
            target = self._tq_target
            if not target:
                break
            time.sleep(TQ_PERIOD)
            pos = c.position()
            now = time.monotonic()
            dt = now - last_t
            speed = (pos - last_pos) / dt
            last_pos, last_t = pos, now
            if abs(speed) > TQ_TRIP * vmax:
                raise SafetyError(
                    T(
                        "速度 {s} inc/s 超過上限 {m} inc/s 的 1.5 倍：力矩已歸零，接著送出 Quick stop。",
                        s=round(speed),
                        m=vmax,
                    )
                )
            step = slope * dt
            goal += max(-step, min(step, target - goal))
            sign = 1 if goal > 0 else -1
            fade = (vmax - speed * sign) / (vmax * TQ_FADE)
            want = int(goal * min(1.0, max(0.0, fade)))
            if want != sent:
                try:
                    c.set_torque(want, confirm=True)
                except SafetyError:
                    # a stop or a zero landed after the loop check (bench 2026-11-12: Halt): a normal end
                    if c.stopped or not self._tq_target:
                        break
                    raise
                sent = want
            if now >= log_at:
                log_at = now + self.POLL_MS / 1000
                _cia402_log(
                    "torque_run",
                    m.node,
                    self.center,
                    detail=f"tq target={target} sent={sent} speed={round(speed)}",
                )

    def do_homing(self):
        m = self._enabled_motor()
        if m is None:
            return
        try:
            method = int_in(self.inputs["hm"].get(), -128, 127, T("Homing method（6098h）"))
        except ValueError as exc:
            return self._warn(str(exc))
        free = self.app.unrestricted
        if self._hm_methods is not None and method not in self._hm_methods and not free:
            return self._warn(
                T(
                    "驅動器不支援 Homing method {n}。支援的 method：{list}",
                    n=method,
                    list=", ".join(map(str, self._hm_methods)),
                )
            )
        try:
            timeout = int_in(self.hm_timeout_s.get(), 1, HM_TIMEOUT_MAX, T("Homing 逾時 (秒)"), free=free)
            travel = int_in(self.hm_travel_inc.get(), 1, HM_TRAVEL_MAX, T("Homing 行程上限 (inc)"), free=free)
        except ValueError as exc:
            return self._warn(str(exc))
        if method == 37:
            what = T("method 37 把目前位置設為 0，馬達不轉。")
        elif method in (33, 34):
            what = T(
                "method {n} 只找編碼器 Z 相：馬達以 Homing 速度轉動，最多約一圈馬達，找到後位置歸零。33 往負方向，34 往正方向。",
                n=method,
            )
            if (
                self._hm_zero
            ):  # bench 2026-11-16: 34 crept at 6099h sub 2 (250 inc/s at vmax 1000), 80 s a turn
                what += "\n" + T(
                    "找 Z 相的速度是 vmax ÷ 4 = {z} inc/s：以一圈馬達 20000 inc 估算，最多約 {s} 秒。",
                    z=self._hm_zero,
                    s=-(-20000 // self._hm_zero),
                )
        elif method in (
            1,
            2,
            3,
        ):  # bench 2026-11-17 (PJI106): Net IO inputs as the switches, 09-xx = 26 / 25 / 27
            what = {
                1: T(
                    "method 1 往負方向找負限位開關：開關 ON 後反轉，OFF 後停在第一個 Z 相。沒有開關訊號時，馬達會一直轉，直到按停止。"
                ),
                2: T(
                    "method 2 往正方向找正限位開關：開關 ON 後反轉，OFF 後停在第一個 Z 相。沒有開關訊號時，馬達會一直轉，直到按停止。"
                ),
                3: T(
                    "method 3 往正方向找原點開關：開關 ON 後反轉，OFF 後停在第一個 Z 相。開始時開關已經 ON，會直接往負方向。沒有開關訊號時，馬達會一直轉，直到按停止。"
                ),
            }[method]
        else:
            what = T(
                "method {n} 要接限位或原點開關。沒有接開關時，馬達會一直轉，直到按停止。",
                n=method,
            )
        if method != 37:
            what += "\n" + T(
                "超過 {s} 秒或走超過 {n} inc 還沒完成時，程式會送出 Quick stop。", s=timeout, n=travel
            )
        if (
            self._beside_minimaster()
            or not self.app.confirm(
                T("CiA 402"),
                T("開始 Homing（method {n}）？", n=method) + f"\n{what}\n" + T("請確認軸周圍淨空。"),
            )
            or self._beside_minimaster()
        ):
            return
        c = m.cia402()

        def start(stopped):
            # bench 2026-11-17: a second homing in the same Enable showed bit 12 (attained) from its first poll,
            # so the travel check never ran and method 1 went 307000 inc. A new Enable clears the bit.
            if method != 37 and c.statusword() & 0x1000:
                raise SafetyError(
                    T("上一次 Homing 的完成狀態還在：請先 Disable voltage 再 Enable，然後再開始 Homing。")
                )
            p0 = c.position()
            if stopped():  # any stop since the click (MIT Disable too, which the SDK does not see here)
                raise SafetyError(T("已按停止：未送出。"))
            if method != 37:  # 37 does not move
                # before the start word: when its answer is lost the drive may be homing all the same
                self._hm_run = (m, time.monotonic(), p0, timeout, travel)
            try:
                c.start_homing(method, confirm=True)
            except (SafetyError, SdoAbortError):  # refused: nothing started
                self._hm_run = None
                raise

        self._submit(
            m,
            "homing",
            f"start method={method}",
            T("CiA 402"),
            start,
            T("已送出 {what}", what=T("開始 Homing")),
        )

    def do_move(self):
        """Absolute PP move, only inside center +/- N. Refused (nothing sent) outside the window or without Enable."""
        m = self.app.require_motor()
        if m is None:
            return
        c = m.cia402()
        if self._busy:
            return self._warn(T("上一個 CiA 402 指令還沒完成，請稍候。"))
        try:
            free = self.app.unrestricted
            window = int_in(self.window_inc.get(), 1, WINDOW_MAX, T("安全窗口 ±N (inc)"), free=free)
            target = int_in(self.target.get(), POS_MIN, POS_MAX, T("目標位置 (inc)"))
        except ValueError as exc:
            return self._warn(str(exc))
        center = self.center
        if center is None:
            return self._warn(T("尚未 Enable：沒有安全窗口中心，未送出。"))
        if abs(target - center) > window:
            return self._warn(
                T(
                    "目標 {t} inc 超出安全窗口（中心 {c} ± {n} inc），未送出。目標是絕對位置，可填 {lo} ~ {hi}。",
                    t=target,
                    c=center,
                    n=window,
                    lo=center - window,
                    hi=center + window,
                )
            )
        if not c.enabled:
            return self._warn(T("請先 Enable"))
        if (
            self._beside_minimaster()
            or not self.app.confirm(
                T("CiA 402 Move"),
                T(
                    "移動到 {t} inc？\n{off}\n安全窗口：{lo} ~ {hi} inc。\n請確認軸周圍淨空。",
                    t=target,
                    off=self._offset_text(target),
                    lo=center - window,
                    hi=center + window,
                ),
            )
            or self._beside_minimaster()
        ):
            return
        gen = self.app.stop_gen
        self._busy = True

        def job():
            if self.app.stop_gen != gen:
                raise SafetyError(T("已按停止：CiA 402 沒有移動。"))
            # re-checked here: a re-Enable may have moved the center since the click
            if self.center is None or abs(target - self.center) > window:
                raise SafetyError(T("目標 {t} inc 超出安全窗口，未送出。", t=target))
            c.move_to(target, relative=False, confirm=True)

        def done(result):
            self._busy = False
            if isinstance(result, JobCancelled):
                return
            if isinstance(result, BaseException):
                self._error(T("CiA 402 Move"), result)
            else:
                self.app.note(T("已送出移動到 {t} inc", t=target), theme.OK)

        self.app.worker.submit(self._logged("move", m, f"start target={target} N={window}", job), done, done)

    # stops: ungated SDO writes, no confirmation, not queued
    def do_halt(self):
        self._stop("halt", T("Halt"), lambda c: c.halt())

    def do_quick_stop(self):
        self._stop("quick_stop", T("Quick stop"), lambda c: c.quick_stop())

    def do_disable_voltage(self, m=None):
        self.center = None  # Disable Voltage voids the window; a Move needs a new Enable (Tk thread)
        self._set_center_text()
        self._stop("disable_voltage", T("Disable Voltage"), lambda c: c.disable_voltage(), m)

    def _stop(self, event: str, what: str, send, m=None) -> None:
        """Runs the stop on a daemon thread. The Worker queue would delay it behind a running poll or move, and a
        Tk call here could block for an SDO timeout. stop_gen makes every queued Enable/Move refuse to run.
        The log rows come after the stop frame and outside its try: a log problem is never a failed stop.
        m: an axis other than the current one (the window's close)."""
        m = m or self.app.require_motor()
        if m is None:
            return
        clicked = datetime.now()
        self.app.count_stop(m)
        self._hm_run = None  # a stopped homing run is no longer watched
        c = m.cia402()

        def run():
            try:
                send(c)
            except Exception as exc:
                self._stop_error = (what, exc)  # _tick reports it
                result = f"error: {type(exc).__name__}: {exc}"
            else:
                result = "ok"
            _cia402_log(event, m.node, self.center, detail="start", when=clicked)
            _cia402_log(event, m.node, self.center, detail=result)

        threading.Thread(target=run, name="hmi-cia402-stop", daemon=True).start()
        self.app.note(T("已送出 {what}", what=what), theme.DANGER)


# --------------------------------------------------------------------------- tool windows
class OverviewWindow(tk.Toplevel):
    """多軸總覽: one row per node, read-only. Reads one online node every tick_ms (round robin), so the SDO
    load does not grow with the number of motors; an offline node is retried every retry_s."""

    KEYS = ("Data01", "Data02", "Data08")

    def __init__(self, app):
        super().__init__(app)
        self.app = app
        self.title(T("多軸總覽"))
        self.geometry("1000x320")
        self.configure(background=theme.BG)
        columns = [
            ("node", "Node", 60, False),
            ("fw", T("韌體"), 230, False),
            ("online", T("連線"), 60, False),
            ("d01", T("馬達狀態"), 80, False),
            ("d02", T("報警"), 60, False),
            ("d08", T("電壓 (V)"), 80, False),
            ("emcy", "EMCY", 110, False),
            ("hb", T("心跳"), 150, True),
        ]
        self._ncols = len(columns)
        self.tree = theme.table(self, columns, height=10)
        self.tree.frame.pack(fill="both", expand=True, padx=8, pady=8)
        self.tree.bind("<Double-1>", self._open_axis)
        self.tick_ms = 500
        self._next = 0
        self.protocol("WM_DELETE_WINDOW", self.close)
        self._job = self.after(10, self._tick)

    def close(self):
        if self._job is not None:
            self.after_cancel(self._job)
            self._job = None
        self.app.overview = None
        self.destroy()

    def _row(self, node, motor):
        ident = motor.identity if node in self.app.online else None  # cached once online: no SDO here
        hb, emcy = motor.heartbeat, motor.last_emcy
        values = {
            "node": node,
            "fw": ident.firmware_version if ident else "",
            "online": T("在線") if node in self.app.online else T("離線"),
            "emcy": f"{emcy.error_code:04X}h" if emcy else "",
            "hb": f"{hb.name}  {hb.age:.1f} s" if hb else "",
        }
        iid = str(node)
        if not self.tree.exists(iid):
            self.tree.insert("", "end", iid=iid, values=[""] * self._ncols)
        for key, value in values.items():
            self.tree.set(iid, key, value)

    def _tick(self):
        self._job = self.after(self.tick_ms, self._tick)
        controller = self.app.controller
        if controller is None:
            return
        motors = controller.motors
        for node, motor in motors.items():
            self._row(node, motor)
        if not motors:
            return
        nodes = sorted(motors)
        node = nodes[self._next % len(nodes)]
        motor = motors[node]

        def fill(result):
            if not self.winfo_exists():
                return
            for key, col in zip(self.KEYS, ("d01", "d02", "d08")):
                r = result.get(key)
                value = "" if r is None else r.value / 100 if key == "Data08" else r.value
                self.tree.set(str(node), col, value)

        # liveness (offline on a timeout, online again on an answer) is App.probe, shared with App._watch
        if self.app.probe(node, lambda: motor.read_monitor(keys=self.KEYS), fill):
            self._next += 1

    def _open_axis(self, _event):
        sel = self.tree.selection()
        if sel:
            self.app.open_axis_monitor(int(sel[0]))


class AxisMonitorWindow(tk.Toplevel):
    """單軸監視 or 單軸診斷: the Monitor (kind "monitor", no Dynamic: it writes RAM 09-17) or Diagnosis page
    bound to one motor, independent of the current axis."""

    def __init__(self, app, motor, kind: str = "monitor"):
        super().__init__(app)
        self.app = app
        self.node = motor.node
        self.kind = kind
        self.title(self._title())
        self.geometry("900x560")
        self.configure(background=theme.BG)
        self.page = MonitorPage(self, app, dynamic=False) if kind == "monitor" else DiagnosisPage(self, app)
        self.page.pack(fill="both", expand=True)
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.page.on_connected(motor)

    def _title(self) -> str:
        return T("Node {n} 監視", n=self.node) if self.kind == "monitor" else T("Node {n} 診斷", n=self.node)

    def show_online(self, online: bool):
        self.title(self._title() + ("" if online else "  " + T("（離線）")))
        if not online:
            self.page.show_unknown()

    def close(self):
        self.page.on_disconnected()
        self.app.axis_windows.pop(self.node if self.kind == "monitor" else (self.node, self.kind), None)
        self.destroy()


class ToolWindow(theme.ShownToplevel):
    """A hidden window that lives as long as the app; show() raises it, closing only hides it."""

    def __init__(self, app, title, page_cls, geometry):
        super().__init__(app)
        self._title = title
        self.title(title)
        self.geometry(geometry)
        self._size: tuple[int, int] | None = tuple(int(v) for v in geometry.split("x"))
        self.configure(background=theme.BG)
        self.page = page_cls(self, app)
        self.page.pack(fill="both", expand=True)
        self.protocol("WM_DELETE_WINDOW", self._close)
        self.withdraw()

    def show(self):
        if self._size:  # first show: grow to the content (larger fonts or scaling), never past the screen
            self.update_idletasks()
            w = min(max(self._size[0], self.winfo_reqwidth()), self.winfo_screenwidth())
            h = min(max(self._size[1], self.winfo_reqheight()), self.winfo_screenheight() - 60)
            self.geometry(f"{w}x{h}")
            self._size = None
        self.deiconify()
        self.lift()
        theme.keep_content_size(self)

    def _close(self):
        self.withdraw()

    can_only = False  # needs CAN frames: hidden on a UART link

    def on_connected(self, motor):
        self.title(f"{self._title}　Node {motor.node}")
        if self.can_only and not self.master.controller.can_frames:
            self._close()  # not only hidden: a page left visible keeps polling objects a UART link lacks
        self.page.on_connected(motor)

    def on_disconnected(self):
        self.title(self._title)
        self.page.on_disconnected()


class MitWindow(ToolWindow):
    can_only = True

    def __init__(self, app):
        super().__init__(app, T("MIT 控制"), MitPage, "940x520")

    def show(self):
        self.page.visible = True
        super().show()

    def active(self) -> bool:
        return self.page.active()

    def stop_stream(self):
        self.page.stop_stream()

    @property
    def _enabling(self):
        return self.page._enabling

    @_enabling.setter
    def _enabling(self, value):
        self.page._enabling = value

    def _close(self):  # closing the MIT window stops it: no hidden window keeps a motor in motor mode
        if self.page.active() or self.page.can_send():
            self.page.disable()
        self.page.visible = False
        self.withdraw()


class Cia402Window(ToolWindow):
    can_only = True

    def __init__(self, app):
        super().__init__(app, T("CiA 402 控制"), Cia402Page, "1100x620")

    def show(self):
        self.page.visible = True
        super().show()

    def active(self) -> bool:
        return self.page.active()

    def _close(self):  # closing stops it, as MIT does: no hidden window keeps the drive energized
        if self.page.active():
            self.page.do_disable_voltage()
        app = self.page.app  # axes left enabled at an axis switch (level 3), never one Mini-Master enabled
        mm = {n for n, kind in (*app.minimaster.held, *app.minimaster.pending) if kind is RunKind.CIA402}
        for m in app.controller.motors.values() if app.controller else ():
            if m is not self.page.motor and m.node not in mm and m._cia402 is not None and m._cia402.enabled:
                self.page.do_disable_voltage(m)
        self.page.visible = False
        self.withdraw()


class NetIoWindow(ToolWindow):
    def __init__(self, app):
        super().__init__(app, "Net IO", NetIoPage, "520x560")

    def _close(self):  # closing does not turn the inputs off (the emergency stop does not either)
        if self.page.motion_on() and not self.page.app.ask(
            "Net IO",
            T(
                "Net IO 仍開著會讓馬達運轉的輸入，關閉視窗不會停止。\n要停請按「否」，再按「全部取消」。\n仍要關閉視窗？"
            ),
            parent=self,
            icon="warning",
        ):
            return
        self.withdraw()

    def show(self):
        if self.page.app.refuse_beside_minimaster("Net IO"):
            return
        super().show()
        if self.page.motor is not None:
            self.page.refresh()


# --------------------------------------------------------------------------- MIT control
class MitPage(ToolPage):
    # key, label, lo, hi, init, decimals, step. Decimals follow the MIT v7 packet resolution
    # (range / (2^bits - 1) at the default ranges: pos 3.8e-4, vel 0.032, kp 0.12, kd 1.2e-3, tau 8.8e-3);
    # more digits carry no information. Steps: user decision 2026-11-09.
    FIELDS = [
        ("pos", "位置 rad", -12.0, 12.0, 0.0, 4, 0.001),
        ("vel", "速度 rad/s", -1.75, 1.75, 0.0, 2, 0.1),
        ("kp", "Kp", 0.0, 100.0, 0.0, 1, 1.0),
        ("kd", "Kd", 0.0, 5.0, 0.0, 3, 0.01),
        ("tau", "前饋力矩 Nm", -5.0, 5.0, 0.0, 3, 0.01),
    ]

    def __init__(self, master, app):
        super().__init__(master, app)
        top = ttk.Frame(self)
        top.pack(fill="x")
        tk.Button(  # same e-stop as the main toolbar: the MIT window often covers it
            top,
            text="■ " + T("緊急停止 (Esc)"),
            command=app.emergency_stop,
            fg=theme.ON_ACCENT,
            bg=theme.STOP_BG,
            activebackground=theme.STOP_BG,
            activeforeground=theme.ON_ACCENT,
            font=("TkHeadingFont", 12),
            padx=12,
            pady=4,
        ).pack(side="right")
        ttk.Button(top, text="Enable (FC)", style="Accent.TButton", command=self.enable).pack(side="left")
        ttk.Button(top, text="Disable (FD)", command=self.disable).pack(side="left", padx=6)
        ttk.Button(top, text=T("目前位置當目標"), command=self.hold_here).pack(side="left")
        ttk.Button(top, text="Set Zero…", command=self.set_zero).pack(side="left", padx=6)
        # ready line, with the stream controls on its right: the check (Motor.prepare, reads only) runs by itself
        # while the window is shown
        ready = ttk.Frame(self)
        ready.pack(fill="x", pady=(8, 0))
        self.ready_dot = tk.Label(ready, text="●", bg=theme.BG, font=("TkDefaultFont", 12))
        self.ready_dot.pack(side="left")
        self.ready_text = ttk.Label(ready, text="")
        self.ready_text.pack(side="left", padx=(4, 0))
        right = ttk.Frame(ready)
        right.pack(side="right")
        ttk.Button(right, text=T("重新檢查"), command=self.recheck).pack(side="left", padx=(0, 12))
        self.stream_btn = ttk.Button(right, text=T("開始連續送出"), command=self.toggle_stream)
        self.stream_btn.pack(side="left")
        ttk.Label(right, text="Hz").pack(side="left", padx=(8, 2))
        self.rate = tk.IntVar(value=200)
        ttk.Spinbox(right, from_=20, to=500, increment=10, textvariable=self.rate, width=5).pack(side="left")
        self.once_btn = ttk.Button(right, text=T("送一幀"), command=self.send_once)
        self.once_btn.pack(side="left", padx=(8, 0))

        grid = ttk.LabelFrame(self, text=T("目標（改動立即套用到連續送出）"), padding=10)
        grid.pack(fill="x", pady=10)
        self.vars = {}
        for r, (key, label, lo, hi, init, digits, step) in enumerate(self.FIELDS):
            var = tk.DoubleVar(value=init)
            self.vars[key] = var
            ttk.Label(grid, text=T(label), width=14).grid(row=r, column=0, sticky="w", pady=3)
            ttk.Label(grid, text=f"{lo:g}", style="Muted.TLabel").grid(row=r, column=1, sticky="e")
            ttk.Scale(  # no keyboard focus: Tab would land on it and End jumps to the range end
                grid,
                from_=lo,
                to=hi,
                variable=var,
                command=self._slid(var, step, digits, lo, hi),
                takefocus=False,
            ).grid(row=r, column=2, sticky="ew", padx=6)
            ttk.Label(grid, text=f"{hi:g}", style="Muted.TLabel").grid(row=r, column=3, sticky="w")
            spin = ttk.Spinbox(
                grid,
                from_=lo,
                to=hi,
                increment=step,
                format=f"%.{digits}f",
                textvariable=var,
                width=9,
                command=self._push,
            )
            spin.grid(row=r, column=4, padx=(10, 0))
            spin.bind("<Return>", lambda _e: self._push())
        grid.columnconfigure(2, weight=1)
        self.range_note = ttk.Label(grid, text="", foreground=theme.DANGER)
        self.range_note.grid(row=len(self.FIELDS), column=0, columnspan=5, sticky="w", pady=(6, 0))

        fb = ttk.LabelFrame(self, text=T("回饋"), padding=10)
        fb.pack(fill="x")
        self.fb_text = tk.StringVar(value="—")
        ttk.Label(fb, textvariable=self.fb_text, font=(app.fonts["mono"], 11)).pack(anchor="w")
        note = T(
            "位置是輸出軸角度（rad）。到達位置範圍的邊界時驅動器會鎖住（error 6），只能用 Reset Drive 解除。\n停止連續送出後 0.1 秒，程式會自動送出 Disable（FD）。"
        )
        ttk.Label(self, text=note, wraplength=theme.em(68), foreground=theme.WARN).pack(
            anchor="w", pady=(10, 0)
        )
        self.streamer: MitStreamer | None = None
        self._enabling = False
        self.visible = False  # set by MitWindow; the check runs only while shown
        self._enabled_gen = None  # app.stop_gen at the last successful Enable; any stop makes it stale
        self._enabled_motor = None
        self._check: tuple[str, str] | None = None  # ("ok" | "fail" | "busy", text) for self.motor
        self.after(100, self._update_feedback)

    def on_disconnected(self):
        self.stop_stream()
        super().on_disconnected()

    _held_pos = None  # the position Enable or 目前位置當目標 put in the field: holding there is not a move

    def _target(self):
        """The five targets. A typed value outside the range shown beside its slider is refused (ValueError),
        never clipped: the spinbox does not limit typed text, and the protocol range is far wider (velocity
        65 rad/s, Kp 500; mit_range gives that one at access level 3). The measured position is accepted as it
        is, outside the slider range too."""
        out, m = [], self.app.motor
        for key, label, lo, hi, *_ in self.FIELDS:
            try:
                value = float(self.vars[key].get())
            except (tk.TclError, ValueError, OverflowError):
                raise ValueError(T("{name} 不是數字，未送出", name=T(label))) from None
            lo, hi = mit_range(key, lo, hi, getattr(m, "limits", None), self.app.unrestricted)
            if not lo <= value <= hi and (key, value) != ("pos", self._held_pos):
                raise ValueError(
                    T(
                        "{name} = {v} 超出 {lo} ~ {hi}，未送出",
                        name=T(label),
                        v=f"{value:g}",
                        lo=f"{lo:g}",
                        hi=f"{hi:g}",
                    )
                )
            out.append(value)
        if m is not None and (refusal := tau_refusal(out[-1], m.limits)):
            raise ValueError(refusal)
        return tuple(out)

    def _checked_target(self):
        """_target(), or None with the reason shown in the window (no box: one would hide the stop button)."""
        try:
            target = self._target()
        except ValueError as exc:
            self.range_note.configure(text=str(exc))
            return None
        self.range_note.configure(text="")
        return target

    def _slid(self, var, step, digits, lo, hi):
        """Scale callback: snap the dragged value to the step so the field shows no long float."""

        def snap(value):
            var.set(snap_value(float(value), step, digits, lo, hi))
            self._push()

        return snap

    def _push(self):
        target = self._checked_target()  # a refused value keeps the last target on the stream
        if self.streamer is not None and target is not None:
            self.streamer.set_target(*target)

    def on_connected(self, motor):
        super().on_connected(motor)
        self._check = None

    def recheck(self):
        if self._check is None or self._check[0] != "busy":
            self._check = None
        self._auto_check()

    def _auto_check(self):
        """Motor.prepare() (reads only: MIT id, control gate, RAM 01-11 = 6, P/V/T ranges) once per motor while
        the window is shown and nothing runs. Its result is the ready line; a failure is not retried by itself."""
        m = self.motor
        if m is None or not self.visible or self.active() or self._check is not None:
            return
        if self.app.mit_group.page.holds(m):  # prepare() holds _op_lock and would block the group's send_mit
            return
        self._check = ("busy", "")

        def done(result):
            if self.motor is not m or isinstance(result, JobCancelled):
                self._check = None
                return
            if isinstance(result, BaseException):
                self._check = ("fail", brief(result))
            else:
                self._check = ("ok", "")

        self.app.worker.submit(m.prepare, done, done)

    def can_send(self) -> bool:
        """MIT frames go out only after an Enable from this window that no stop, FD or watchdog has ended."""
        m = self.motor
        return (
            m is not None
            and self._enabled_motor is m
            and self._enabled_gen == self.app.stop_gen
            and not m.watchdog_tripped
            and not self.app.mit_group.page.holds(m)
        )

    def _ready_state(self) -> tuple[str, str]:
        """(colour, text) for the ready line."""
        m = self.motor
        if m is None:
            return theme.MUTED, T("未連線")
        if self.streamer is not None and self.streamer.running:
            return theme.OK, T("運轉中：連續送出 MIT")
        if self._enabling:
            return theme.WARN, T("Enable 中…")
        if self.can_send():
            return theme.WARN, T("已 Enable，未連續送出")
        if m.watchdog_tripped:
            return theme.DANGER, T("看門狗已送 FD：要再 Enable 才能送出")
        kind, text = self._check or ("busy", "")
        if kind == "fail":
            return theme.DANGER, T("未就緒：{e}", e=text)
        if kind == "busy":
            return theme.MUTED, T("檢查中…")
        if m.limits is None:
            return theme.MUTED, T("參數已變更，按「重新檢查」或直接 Enable")
        lim = m.limits
        return theme.OK, T(
            "就緒：按 Enable 開始。編碼範圍：位置 ±{p} rad、速度 ±{v} rad/s、力矩 ±{t} Nm",
            p=lim.p_max,
            v=lim.v_max,
            t=lim.t_max,
        )

    def active(self) -> bool:
        return self._enabling or (self.streamer is not None and self.streamer.running)

    def enable(self):
        """FC, then streaming starts at once on the worker thread (the 0.1 s watchdog would otherwise send FD
        before a click could start it). The first target is the current position with the gains shown.
        The streamer is registered here, on the Tk thread, so stop/e-stop always reach it; an e-stop while
        this job waits or runs (app.stop_gen changes) cancels it."""
        m = self.app.require_motor()
        if m is None or self.active() or self._checked_target() is None:
            return
        if self.app.mit_group.page.holds(m):
            self.app.warn("Enable", T("Node {n} 由 {w} 控制中，請先停止。", n=m.node, w=T("MIT 多軸控制")))
            return
        if self.app.refuse_beside_minimaster("Enable"):
            return
        if self.app.stopping():
            self.app.warn("Enable", T("已按停止，未送出"))
            return
        refusal = self.app.mit_group.page.bus_refusal(self._rate())
        if refusal:
            self.app.warn("Enable", refusal)
            return
        gen = self.app.stop_gen
        if not self.app.confirm(
            "Enable",
            T(
                "馬達會激磁並出力，請確認軸周圍淨空。\n\n送出 FC（進入 motor mode）並開始連續送出 MIT？\n目標位置會先設成目前位置；Kp {kp}、Kd {kd}、前饋力矩 {tau} Nm。",
                kp=self.vars["kp"].get(),
                kd=self.vars["kd"].get(),
                tau=self.vars["tau"].get(),
            ),
            m,
        ):
            return
        if self.app.stop_gen != gen:  # Esc while the box was open: a stop outranks the yes
            log.info("mit enable cancelled by a stop during the confirm", node=m.node)
            self.app.stop_written_net_io([m])
            return
        if self.app.stopping():
            self.app.warn("Enable", T("已按停止，未送出"))
            return
        if self.app.refuse_beside_minimaster("Enable"):
            return
        target = self._checked_target()  # the range may have been read again while the box was open
        if target is None:
            self.app.warn("Enable", self.range_note.cget("text"))
            return
        self.stop_stream()
        _pos, _vel, kp, kd, tau = target
        streamer = self.streamer = MitStreamer(m, self._rate())
        self._enabling = True

        def cancelled():
            return self.app.stop_gen != gen or streamer is not self.streamer

        pended: list = []

        def pend():
            pended.append(m)
            self.app.pend_net_io_stops([m])

        def go():
            if cancelled():
                pend()
                return None
            if refusal := tau_refusal(tau, m.prepare()):
                raise SafetyError(refusal)
            seq = m.state.seq if m.state else 0
            if cancelled():
                pend()
                return None
            m.enable()
            log.info("mit enable", node=m.node, kp=kp, kd=kd, tau=tau)
            pos = m.wait_state(0.3, after_seq=seq).pos
            streamer.set_target(pos, 0.0, kp, kd, tau)
            if not cancelled():
                streamer.start()
            if cancelled():  # a stop landed during the FC: undo
                streamer.stop()
                pend()
                m.disable()
                return None
            return pos

        def stop_net_io():
            try:
                self.app.stop_written_net_io([m])
            finally:
                self.app.end_net_io_stops([m])

        def done(pos):
            self._enabling = False
            if isinstance(pos, JobCancelled):
                return  # dropped by the e-stop, which already sent FD and stopped the streamer
            if isinstance(pos, BaseException):
                if not pended:
                    pend()
                try:
                    self._stop_stream_for_fd(streamer)
                    self._send_fd(m)
                finally:
                    stop_net_io()
                log.error(
                    "mit enable failed", node=m.node, error=brief(pos)
                )  # bench 2026-11-16: left no trace
                self.after(0, lambda: self.app.error("Enable", describe(pos), parent=self))
                return
            if pos is None:
                stop_net_io()
                return
            self._enabled_gen, self._enabled_motor = gen, m
            self._check = ("ok", "")
            self._held_pos = round(pos, 4)
            self.vars["pos"].set(self._held_pos)
            self.vars["vel"].set(0.0)
            self.stream_btn.configure(text=T("停止連續送出"))

        self.app.worker.submit(go, done, done)

    def disable(self):
        self._enabled_gen = None
        self.app.count_stop(self.motor)
        self._stop_stream_for_fd()
        if self.app.mit_group.page.holds(self.motor):  # never one axis of a group: FD to all of them
            self.app.mit_group.page.disable()
            return
        m = self.motor
        if m is None:
            return
        if self._send_fd(m):
            log.info("mit disable", node=m.node)
        self.app.stop_written_net_io([m])

    def _stop_stream_for_fd(self, streamer=None) -> None:
        """Stop streamer (default: the window's stream) before an FD; a failure is logged, never skips the FD."""
        try:
            if streamer is None:
                self.stop_stream()
            else:
                streamer.stop()
        except Exception as exc:
            log.error("mit: stream stop failed", detail=f"{type(exc).__name__}: {exc}")

    def _send_fd(self, m) -> bool:
        """FD to m. A failed send is the one thing the operator must be told at once, in plain words."""
        live = self.app.controller.motors if self.app.controller is not None else {}
        if live.get(m.node) is not m:
            return False
        try:
            m.disable()
            return True
        except Exception as exc:
            log.error("mit disable: FD not sent", node=m.node, detail=f"{type(exc).__name__}: {exc}")
            text = T("停止命令沒有送出，請立即切斷馬達電源！\n（FD 送出失敗：{e}）", e=exc)
            self.after(0, lambda: messagebox.showerror("MIT", text, parent=self))
            return False

    def hold_here(self):
        if self.motor is not None and self.motor.state is not None:
            self._held_pos = round(self.motor.state.pos, 4)
            self.vars["pos"].set(self._held_pos)
            self.vars["vel"].set(0.0)
            self._push()

    def set_zero(self):
        m = self.app.require_motor()
        if m is None:
            return
        if self.active() or self.can_send() or self.app.mit_group.page.holds(m):  # a position step
            self.app.warn("Set Zero", T("請先按 Disable，再設定零點。"), parent=self)
            return
        if self.app.confirm(
            "Set Zero",
            T("把目前位置設為零點？\n零點會永久保留（Reset Drive 後仍在），原零點無法復原。\n請先 Disable。"),
            m,
        ):
            self.app.run(lambda: m.set_zero(confirm=True), None, "Set Zero")

    def _rate(self) -> int:
        """The Hz spinbox clamped to MitStreamer.RATE_RANGE (typed text is not limited by the spinbox)."""
        try:
            rate = int(self.rate.get())
        except (tk.TclError, ValueError, OverflowError):
            rate = 200
        rate = int(min(MitStreamer.RATE_RANGE[1], max(MitStreamer.RATE_RANGE[0], rate)))
        self.rate.set(rate)
        return rate

    def send_once(self):
        m = self.app.require_motor()
        if m and not self.can_send():
            messagebox.showwarning("MIT", T("請先按 Enable"))
            return
        if self.app.refuse_beside_minimaster("MIT", box=False):
            return
        target = self._checked_target() if m else None
        if target is None:
            return
        gen = self.app.stop_gen

        def send():
            if self.app.stop_gen != gen:  # Disable sends its FD at once, ahead of this queued frame
                raise JobCancelled()
            m.send_mit(*target)

        self.app.run(send, None, T("送出 MIT"))

    def toggle_stream(self):
        if self.streamer is not None and self.streamer.running:
            self.stop_stream()
            return
        m = self.app.require_motor()
        if m is None or self._enabling:
            return
        self.stop_stream()
        if not self.can_send() or m.limits is None:
            messagebox.showwarning("MIT", T("請先按 Enable"))
            return
        if self.app.refuse_beside_minimaster("MIT", box=False):
            return
        target = self._checked_target()
        if target is None:
            return
        refusal = self.app.mit_group.page.bus_refusal(self._rate())
        if refusal:
            self.app.warn("MIT", refusal)
            return
        self.streamer = MitStreamer(m, self._rate())
        self.streamer.set_target(*target)
        self.streamer.start()
        self.stream_btn.configure(text=T("停止連續送出"))

    def stop_stream(self):
        if self.streamer is not None:
            self.streamer.stop()
        self.stream_btn.configure(text=T("開始連續送出"))

    def _update_feedback(self):
        self._auto_check()
        colour, text = self._ready_state()
        self.ready_dot.configure(fg=colour)
        self.ready_text.configure(text=text)
        running = self.streamer is not None and self.streamer.running
        self.once_btn.state(["!disabled"] if self.can_send() and not running else ["disabled"])
        self.stream_btn.state(["!disabled"] if running or self.can_send() else ["disabled"])
        m = self.motor
        if m is not None and m.state is not None:
            s = m.state
            line = (
                f"pos {s.pos:+8.4f} rad   vel {s.vel:+6.2f} rad/s   tau {s.tau:+7.3f} Nm\n"
                f"error {s.error_code:#x} {s.error_name}   MOS {s.mos_temp_raw}   motor {s.motor_temp_raw}   "
                f"age {s.age * 1000:5.0f} ms"
            )
            if self.streamer is not None:
                line += f"   sent {self.streamer.sent}"
                if self.streamer.error is not None:
                    line += "\n" + T("停止：{e}", e=self.streamer.error)
                    self.stream_btn.configure(text=T("開始連續送出"))
            if m.watchdog_tripped:
                line += "   " + T("看門狗已送 FD")
            self.fb_text.set(line)
        self.after(100, self._update_feedback)


# --------------------------------------------------------------------------- Net IO
_ENUM_ITEM = re.compile(r"(\d+)\s*=\s*([^,]+?)\s*(?:,|\.?$)")
# 09-01..15 functions that can make the motor turn (mdi2 09-01 text): shown in red
_MOTION_FUNCTIONS = {1, 2, 14, 27}  # S/S/FWD, CCW/CW/REV, SERVO-ON, HOME


def _net_io_params(m):
    """RAM 09-01..09-15 and 09-16, or None when the parameter file lacks them (functions UNKNOWN)."""
    pids = [f"09-{i:02d}" for i in range(1, 17)]
    if not m.catalog or any(pid not in m.catalog for pid in pids):
        return None
    raws = tuple(m.read_raw(pid, "ram") for pid in pids)
    return raws[:15], raws[15]


def _enum_from_text(text: str) -> dict[int, str]:
    """'0=NC, 1=S/S(SC)/FWD(CC), ...' (DRIVERLIST description) -> {0: 'NC', 1: 'S/S(SC)/FWD(CC)', ...}."""
    return {int(k): v.strip() for k, v in _ENUM_ITEM.findall(text)}


class NetIoPage(ToolPage):
    """Net IO (CANopen v8: 3014h Net-IO Xin RW). Bit n is remote input Xn, whose function is parameter
    09-(n+1); 0 = NC (no function). Only assigned inputs are shown, as plain check boxes (user 2026-10-07)."""

    def __init__(self, master, app):
        super().__init__(master, app)
        self.header = ttk.Label(self, text="Net IO", font=("TkHeadingFont", 12))
        self.header.pack(anchor="w")
        ttk.Label(
            self,
            text=T("紅字功能會讓馬達運轉；黃色＝尚未送出。"),
            style="Muted.TLabel",
            wraplength=theme.em(37),
        ).pack(anchor="w", pady=(2, 8))
        self.box = ttk.Frame(self)
        self.box.pack(fill="both", expand=True)
        self.note = ttk.Label(self, text="", style="Muted.TLabel", wraplength=theme.em(37))
        self.note.pack(anchor="w", pady=(6, 0))
        bar = ttk.Frame(self)
        bar.pack(fill="x", pady=(10, 0))
        ttk.Button(bar, text=T("送出訊號"), style="Accent.TButton", command=self.write).pack(side="left")
        ttk.Button(bar, text=T("全部取消"), command=self.all_off).pack(side="left", padx=6)
        ttk.Button(bar, text=T("重新讀取"), command=self.refresh).pack(side="left")
        self.instant = tk.BooleanVar(value=True)
        ttk.Checkbutton(bar, text=T("立即傳送"), variable=self.instant).pack(side="left", padx=6)
        self.x_vars = [tk.BooleanVar() for _ in range(15)]  # X0..X14: 09-01..09-15 (X15 has no function)
        self.functions = [tk.StringVar(value="") for _ in range(15)]
        self.visible_bits: list[int] = []
        self._rows: dict[int, tuple] = {}
        self.motion_bits: set[int] = set()
        self._drive_x = 0
        self._sending = 0  # sends queued or on the wire: what X will be is not known until they end
        self._read_node = None
        self._snapshot = None  # (09-01..15, 09-16) as read; a send re-reads them and aborts on any change
        self._blocked = ""  # why sending is refused for the axis that was read
        # axes the page left with a run input on (axis switch at access level 3): motor -> this session wrote X
        self._left_on: dict = {}

    def on_connected(self, motor):
        super().on_connected(motor)
        self._clear()
        if self.winfo_toplevel().state() == "normal":  # open window: show the new axis right away
            self.refresh()

    def on_disconnected(self):
        if self.motor is not None and self._run_input_on():
            self._left_on[self.motor] = self.motor.net_io_on
        super().on_disconnected()
        self._clear()

    def _clear(self):
        self._read_node = None  # write() needs a read of the current axis first
        self._drive_x = 0
        self._snapshot = None
        self._blocked = ""
        self.motion_bits = set()
        self.header.configure(text="Net IO")
        for var in self.x_vars:
            var.set(False)
        for var in self.functions:
            var.set("")
        self._show_rows([], 0)

    def _run_input_on(self) -> bool:
        return any(self._drive_x >> b & 1 for b in self.motion_bits)

    def left_on(self) -> list:
        """The connected motors the page left with a run input on. One ends at a read of that motor; an X this
        session wrote also at its acknowledged X = 0 (Motor.net_io_on)."""
        live = self.app.controller.motors if self.app.controller is not None else {}
        return [m for m, ours in self._left_on.items() if live.get(m.node) is m and (m.net_io_on or not ours)]

    def motion_on(self) -> bool:
        """True while the drive's last read X has an input on whose function runs the motor, on this axis or
        one the page left, and while a send is on its way (the axis, the language and the driver file stay as
        they are until it ends)."""
        return bool(self._sending) or self._run_input_on() or bool(self.left_on())

    def sending_to(self, m) -> bool:
        """A send of this window to motor m is queued or on the wire: it controls m until the send ends."""
        return bool(self._sending) and self.motor is m

    def pending_bits(self) -> set[int]:
        """Inputs ticked differently from the drive's last read value (not sent yet)."""
        return {b for b, v in enumerate(self.x_vars) if v.get() != bool(self._drive_x >> b & 1)}

    def _toggle(self, bit: int):
        self.x_vars[bit].set(not self.x_vars[bit].get())
        self._clicked()

    def _clicked(self):
        self._mark()
        if self.instant.get():
            self.write()

    def _show_rows(self, bits: list[int], unassigned: int, note: str = ""):
        """One check box per assigned input; NC inputs are only counted in the note."""
        for child in self.box.winfo_children():
            child.destroy()
        self._rows = {}
        self.visible_bits = bits
        for bit in bits:
            row = tk.Frame(self.box, bg=theme.BG)
            row.pack(fill="x", pady=1)
            box = tk.Checkbutton(
                row, variable=self.x_vars[bit], command=self._clicked, bg=theme.BG, highlightthickness=0
            )
            box.pack(side="left")
            num = tk.Label(row, text=f"X{bit}", width=4, anchor="w", bg=theme.BG)
            num.pack(side="left")
            num.bind("<Button-1>", lambda _e, b=bit: self._toggle(b))
            label = tk.Label(row, textvariable=self.functions[bit], anchor="w", bg=theme.BG)
            label.pack(side="left", fill="x", expand=True)
            label.bind("<Button-1>", lambda _e, b=bit: self._toggle(b))
            if bit in self.motion_bits:
                label.configure(fg=theme.DANGER)
            self._rows[bit] = (row, box, num, label)
        if unassigned and not note:
            note = T("其餘 {n} 個輸入未指定功能（參數 09-01～09-15 設為 0 = NC），勾選無作用。", n=unassigned)
        self.note.configure(text=note)
        self._mark()

    def _mark(self):
        pending = self.pending_bits() if self._read_node is not None else set()
        for bit, widgets in self._rows.items():
            bg = theme.PENDING_BG if bit in pending else theme.BG
            for widget in widgets:
                widget.configure(bg=bg)

    def refresh(self, m=None):
        m = m or self.app.require_motor()
        if m is None:
            return
        gen, count, stopping = self.app.stop_gen, self.app.net_io_stop_count(m.node), self.app.stopping()

        def read():
            x, _y = m.read_net_io()
            snapshot = _net_io_params(m)
            funcs = {}
            if snapshot is not None:
                for i, raw in enumerate(snapshot[0]):
                    names = _enum_from_text(m.catalog[f"09-{i + 1:02d}"].description)
                    funcs[i] = (raw, names.get(raw, f"{raw}（?）"), raw in names)
            refused = snapshot is not None and bool(m.net_io_stop_refusal(snapshot[1]))
            return x, funcs, snapshot, refused, m.net_io_logic_row

        def done(result):
            if self.motor is not m:
                return  # the axis changed while this read was queued
            x, funcs, snapshot, refused, logic_row = result
            self._left_on.pop(m, None)
            self._read_node = m.node
            self._drive_x = x
            self._snapshot = snapshot
            self.header.configure(text=T("Node {n} 的 Net IO", n=m.node))
            # unknown codes count as able to move the motor: the text skips some numbers
            self.motion_bits = {
                b for b, (raw, _n, known) in funcs.items() if raw in _MOTION_FUNCTIONS or not known
            }
            keep_ticks = self._sending or stopping or bool(self._stopped_since(m.node, gen, count))
            for bit in range(15):
                if not keep_ticks:
                    self.x_vars[bit].set(bool(x >> bit & 1))
                self.functions[bit].set(funcs[bit][1] if bit in funcs else "")
            assigned = [b for b in range(15) if b in funcs and funcs[b][0] != 0]
            note = ""
            if snapshot is None:
                self._blocked = note = T("無法讀取輸入功能（沒有對應的參數檔），不能送出。")
            elif refused:
                self._blocked = note = (
                    T("參數 09-16 不是 0（反向邏輯：不勾＝開啟），本視窗不支援，不能送出。")
                    if logic_row
                    else T("參數檔的 09-16 不是 Net IO 作動邏輯，停止時無法確定能關閉輸入，不能送出。")
                )
            else:
                self._blocked = ""
            self._show_rows(assigned if snapshot is not None else [], 15 - len(assigned), note)

        self.app.run(read, done, "Net IO")

    def _writable(self):
        m = self.app.require_motor()
        if m is None:
            return None
        if reason := self._unwritable(m):
            self.app.warn(T("寫入 Net IO X"), reason)
            return None
        return m

    def _unwritable(self, m) -> str:
        if self._read_node != m.node:
            return T("請先讀取 Node {n} 的 Net IO。", n=m.node)
        return self._blocked

    def _stopped_since(self, node: int, gen: int, count: int) -> str:
        if self.app.net_io_stopped_since(node, gen, count):
            return self.app.net_io_stopped_text(node)
        return ""

    def _send(self, m, x: int):
        """Write X only if 09-01..16 still match what the window shows (no stale labels)."""
        snapshot, gen, count = self._snapshot, self.app.stop_gen, self.app.net_io_stop_count(m.node)
        if x and (reason := self._stopped_since(m.node, gen, count)):
            self.app.warn(T("寫入 Net IO X"), reason)
            return

        stopped = ""

        def stop() -> bool:
            nonlocal stopped
            stopped = self._stopped_since(m.node, gen, count)
            return bool(stopped)

        def send():
            if x and stop():
                raise SafetyError(stopped)
            if _net_io_params(m) != snapshot:  # also for 0: under inverted 09-16 logic 0 switches inputs on
                raise ConfigError(
                    T(
                        "Node {n} 的輸入功能（09-01～09-16）在讀取後被改過，沒有送出；請按「重新讀取」。",
                        n=m.node,
                    )
                )
            log.info("net io write", node=m.node, x=f"{x:04X}h")
            try:
                m.write_net_io(x, confirm=True, stop=stop if x else None)
            except SafetyError as exc:
                if stopped:
                    raise SafetyError(stopped) from exc
                raise

        def ended(result):
            self._sending -= 1
            if isinstance(result, BaseException) and (
                stopped or self.app.stop_gen != gen or self.app.net_io_stop_count(m.node) != count
            ):
                self.clear_ticks()
            if not isinstance(result, JobCancelled) and self.motor is m:
                self.refresh(m)

        self._sending += 1
        self.app.run(send, ended, T("寫入 Net IO"), keep=not x, on_error=ended)

    def write(self):
        m = self._writable()
        if m is None:
            return
        x = sum(1 << b for b in self.visible_bits if self.x_vars[b].get())  # unassigned inputs go out as 0
        self._send(m, x)

    def all_off(self):
        m = self.app.require_motor()
        if m is None:
            return
        if left := self.left_on():  # 全部取消 is the stop the close confirm names: it reaches those axes too
            self._left_on = dict.fromkeys(left, True)  # from here Motor.net_io_on says when each is cleared
            log.info("net io all off", left=[n.node for n in left])
            self.app.stop_net_io(left)
        if reason := self._unwritable(m):
            self.app.stop_written_net_io([m])
            self.app.note(f"{T('寫入 Net IO X')}：{reason}", theme.DANGER)
            return
        self.clear_ticks()
        log.info("net io all off", node=m.node)
        self.app.stop_net_io([m])

    def clear_ticks(self):
        for var in self.x_vars:
            var.set(False)
        self._mark()
