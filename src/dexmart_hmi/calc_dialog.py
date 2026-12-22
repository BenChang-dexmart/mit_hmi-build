import tkinter as tk
from tkinter import ttk

from dexmart.errors import (
    ReadbackError,
    SafetyError,
)
from dexmart.motor import ENGINEER_LEVEL, NODE_ID_PARAM
from dexmart.params import LIMIT_TABLES

from . import log, theme
from .i18n import T
from .page_base import apply_notice
from .worker import brief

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
        hidden = app.hidden(entry)
        self.title(pid if hidden else f"{pid}: {entry.name}")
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
        if entry.enum and not hidden:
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
