"""Copy the EEP parameters of the current axis to other drives on the bus (golden-sample copy, HMI-CR-11).

Per target: back up its EEP to JSON, write the source values with Motor.write_many (every check runs before
the first frame, stops at the first failure), read EEP again and list what still differs. 09-19 (node id) is
never copied; 09-xx and any ids the user lists can be left out. A target of another model or firmware is
selectable but marked red and confirmed again. Parameter writes only: nothing here makes a motor move."""

import re
import tkinter as tk
from datetime import datetime
from tkinter import messagebox, ttk

from dexmart.motor import NODE_ID_PARAM

from . import log as hlog
from . import theme
from .i18n import T
from .worker import brief

_PID = re.compile(r"^\d\d-\d\d$")


def backup_dir():
    return hlog.log_dir().parent / "backups"


def parse_excluded(text: str) -> set[str]:
    """'01-07, 05-02' -> {'01-07', '05-02'}; raises ValueError naming the bad item."""
    out = set()
    for item in re.split(r"[,\s，、]+", text.strip()):
        if not item:
            continue
        if not _PID.match(item):
            raise ValueError(T("不是參數編號（GG-II）：{v}", v=item))
        out.add(item)
    return out


def mismatch(source, target, confirmed=lambda m: True) -> str:
    """Empty when the target is the same model and firmware as the source, else why not. confirmed(motor) is
    False when the model came from the connection settings, not 1008h: two such drives may differ."""
    why = []
    if not (confirmed(source) and confirmed(target)):
        why.append(T("型號未確認"))
    if target.model.name != source.model.name:
        why.append(T("型號不同"))
    if target.identity.firmware_version != source.identity.firmware_version:
        why.append(T("韌體不同"))
    return "、".join(why)


def copy_values(snapshot, excluded: set[str], skip_comm: bool) -> dict[str, int]:
    values = snapshot.writable_values()
    return {
        k: v
        for k, v in values.items()
        if k != NODE_ID_PARAM and k not in excluded and not (skip_comm and k.startswith("09-"))
    }


def offset_ids(catalog) -> list[str]:
    """Rows whose parameter-file name says Offset or calibration (encoder, Hall and phase offsets, the position
    correction 01-23/24): per-motor values, left out by default. Two PJI106 of the same firmware differed in
    01-23/24 only among them (bench 2026-11-12: 65534/60549 against 0/21)."""
    words = ("offset", "校正", "correction", "calibrat")
    return sorted(pid for pid, e in (catalog or {}).items() if any(w in e.name.lower() for w in words))


def motor_offset_ids(motor) -> list[str]:
    """offset_ids of the file in use, plus those of the firmware's own file while 進階設定 chose another one:
    the names of that other file may not say which rows are this motor's calibration."""
    return sorted({*offset_ids(motor.catalog), *offset_ids(motor.firmware_catalog)})


def copy_to(values: dict[str, int], target, stamp: str, stop=None) -> dict:
    """One target: backup, write, read back. Every failure goes into the report; nothing raises."""
    report = {
        "node": target.node,
        "backup": "",
        "written": 0,
        "unchanged": 0,
        "not_run": 0,
        "error": "",
        "diff": [],
    }
    try:
        before = target.read_all("eep")
        folder = backup_dir()
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"eep-node{target.node}-{stamp}.json"
        before.save_json(path)
    except Exception as exc:  # no backup: nothing is written to this target
        report["error"] = T("備份失敗，未寫入：{e}", e=brief(exc))
        return report
    report["backup"] = str(path)
    try:
        results = target.write_many(values, "eep", confirm=True, stop=stop)
    except Exception as exc:  # refused before the first frame (range, mask, gate): nothing was written
        report["error"] = brief(exc)
        return report
    for r in results:
        if r.status == "failed":
            report["error"] = f"{r.id}: {r.error}"
        elif r.status in report:
            report[r.status] += 1
    try:
        after = target.read_all("eep")
    except Exception as exc:
        report["error"] = (report["error"] + "; " if report["error"] else "") + T(
            "讀回失敗：{e}", e=brief(exc)
        )
        return report
    report["diff"] = [
        (k, v, after.values.get(k)) for k, v in sorted(values.items()) if after.values.get(k) != v
    ]
    return report


def report_text(rep: dict) -> str:
    head = T(
        "Node {n}：寫入 {w}、相同 {u}、未執行 {x}",
        n=rep["node"],
        w=rep["written"],
        u=rep["unchanged"],
        x=rep["not_run"],
    )
    lines = [head + ("　" + T("失敗：{e}", e=rep["error"]) if rep["error"] else "")]
    if rep["diff"]:
        lines.append(
            "　"
            + T("讀回仍不同 {k} 列：", k=len(rep["diff"]))
            + ", ".join(f"{k} {v}→{b}" for k, v, b in rep["diff"][:12])
            + (" …" if len(rep["diff"]) > 12 else "")
        )
    elif not rep["error"]:
        lines.append("　" + T("讀回與來源相同"))
    if rep["backup"]:
        lines.append("　" + T("備份：{p}", p=rep["backup"]))
    return "\n".join(lines)


class CopyDialog(tk.Toplevel):
    def __init__(self, app):
        super().__init__(app)
        self.app = app
        self._confirmed = lambda m: app.model_source.get(m.node) == "device_name"
        self.source = app.motor
        self.title(T("參數複製到多顆馬達"))
        self.configure(background=theme.BG)
        outer = ttk.Frame(self, padding=14)
        outer.pack(fill="both", expand=True)
        src = self.source
        ttk.Label(
            outer,
            text=T(
                "來源：Node {n}  {m}  {d}  {f}（讀取 EEP）",
                n=src.node,
                m=src.model.name,
                d=src.identity.device_name,
                f=src.identity.firmware_version,
            )
            + ("  " + app.model_mark(src) if app.model_mark(src) else ""),
            font=("TkHeadingFont",),
        ).pack(anchor="w")
        box = ttk.LabelFrame(outer, text=T("目標馬達（可多選）"), padding=8)
        box.pack(fill="x", pady=(10, 0))
        self.targets: dict[int, tk.BooleanVar] = {}
        self.mismatch: dict[int, str] = {}
        others = [n for n in sorted(app.controller.motors) if n != src.node and n in app.online]
        if not others:
            ttk.Label(box, text=T("匯流排上沒有其他在線的馬達。"), style="Muted.TLabel").pack(anchor="w")
        for n in others:
            m = app.controller.motors[n]
            why = mismatch(src, m, self._confirmed)
            self.mismatch[n] = why
            var = self.targets[n] = tk.BooleanVar(value=False)
            row = ttk.Frame(box)
            row.pack(fill="x", pady=1)
            ttk.Checkbutton(row, variable=var).pack(side="left")
            text = f"Node {n}   {m.model.name}   {m.identity.device_name}   {m.identity.firmware_version}"
            tk.Label(
                row,
                text=text + (f"   ⚠ {why}" if why else ""),
                bg=theme.BG,
                fg=theme.DANGER if why else theme.TEXT,
                anchor="w",
            ).pack(side="left", fill="x")
        ex = ttk.LabelFrame(outer, text=T("不複製"), padding=8)
        ex.pack(fill="x", pady=(10, 0))
        ttk.Label(ex, text=T("09-19 Node ID：一律不複製")).pack(anchor="w")
        self.skip_comm = tk.BooleanVar(value=True)
        ttk.Checkbutton(ex, text=T("通訊設定 09-xx"), variable=self.skip_comm).pack(anchor="w")
        self.offsets = motor_offset_ids(src)
        self.skip_offsets = tk.BooleanVar(value=bool(self.offsets))
        ttk.Checkbutton(
            ex,
            text=T(
                "偏移與校正類（參數名含 Offset 或校正，每顆馬達各自的值）：{p}",
                p=", ".join(self.offsets) or "-",
            ),
            variable=self.skip_offsets,
            state="normal" if self.offsets else "disabled",
        ).pack(anchor="w")
        row = ttk.Frame(ex)
        row.pack(fill="x", pady=(4, 0))
        ttk.Label(row, text=T("其他參數（逗號分隔，例如 01-07, 05-02）：")).pack(side="left")
        self.extra = ttk.Entry(row, width=30)
        self.extra.pack(side="left", fill="x", expand=True, padx=(6, 0))
        ttk.Label(
            outer,
            text=T(
                "寫入目標的 EEP，每顆先備份成 JSON。寫入後重新讀取並列出與來源不同的列。驅動器重新上電後才生效。"
            ),
            style="Muted.TLabel",
            wraplength=theme.em(56),
            justify="left",
        ).pack(anchor="w", pady=(10, 0))
        self.result = tk.Text(outer, height=10, width=90, wrap="word", relief="flat")
        self.result.pack(fill="both", expand=True, pady=(8, 0))
        self.result.configure(state="disabled")
        buttons = ttk.Frame(outer)
        buttons.pack(fill="x", pady=(10, 0))
        self.go_btn = ttk.Button(buttons, text=T("開始複製"), style="Accent.TButton", command=self.start)
        self.go_btn.pack(side="right")
        ttk.Button(buttons, text=T("關閉"), command=self.destroy).pack(side="right", padx=(0, 8))
        self.busy = False

    def _show(self, text: str):
        self.result.configure(state="normal")
        self.result.delete("1.0", "end")
        self.result.insert("end", text)
        self.result.configure(state="disabled")

    def start(self):
        if self.busy:
            return
        controller = self.app.controller
        if controller is None or controller.motors.get(self.source.node) is not self.source:
            messagebox.showwarning(T("參數複製"), T("連線已變更，請重新開啟此視窗。"), parent=self)
            self.destroy()
            return
        chosen = [n for n, v in self.targets.items() if v.get()]
        if not chosen:
            messagebox.showwarning(T("參數複製"), T("請勾選目標馬達。"), parent=self)
            return
        try:
            excluded = parse_excluded(self.extra.get()) | (
                set(self.offsets) if self.skip_offsets.get() else set()
            )
        except ValueError as exc:
            messagebox.showwarning(T("參數複製"), str(exc), parent=self)
            return
        for n in chosen:  # 01-11 goes with the copy: never into an axis under MIT, CiA 402 or Multi-Drive
            if self.app.refuse_while_controlled(T("參數複製"), controller.motors[n]):
                return
        text = T("把 Node {s} 的 EEP 參數寫入 Node {t}？", s=self.source.node, t=", ".join(map(str, chosen)))
        locked = self.app.locked_ids(self.source.catalog)
        if locked:
            excluded |= locked
            text += "\n\n" + T("工程級參數 {k} 個不會寫入（需要存取等級 3）。", k=len(locked))
        odd = [f"Node {n}：{self.mismatch[n]}" for n in chosen if self.mismatch[n]]
        if odd:
            text += "\n\n" + T("注意，下列目標與來源不同：") + "\n" + "\n".join(odd)
        if not messagebox.askyesno(T("參數複製"), text, icon="warning", parent=self):
            return
        hlog.info("copy params", source=self.source.node, targets=chosen, excluded=sorted(excluded), odd=odd)
        source, motors, skip_comm = self.source, controller.motors, self.skip_comm.get()
        gen = self.app.stop_gen
        app = self.app
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        self.busy = True
        self.go_btn.state(["disabled"])
        self._show(T("進行中，請耐心等待…"))

        def job():
            snapshot = source.read_all("eep")
            values = copy_values(snapshot, excluded, skip_comm)
            reports = []
            for n in chosen:
                if app.stop_gen != gen:  # e-stop: no further target is written
                    reports.append({"node": n, "stopped": True})
                    continue
                # an e-stop during a target leaves its remaining rows not_run
                reports.append(copy_to(values, motors[n], stamp, stop=lambda: app.stop_gen != gen))
            return reports

        def done(reports):
            self.busy = False
            if isinstance(reports, BaseException):  # only the source read can raise: nothing was written
                hlog.info("copy params", error=f"{type(reports).__name__}: {reports}")
            else:
                for r in reports:  # logged even when the dialog was closed meanwhile
                    hlog.info(
                        "copy params result",
                        **{k: v for k, v in r.items() if k != "diff"},
                        diff=len(r.get("diff", [])),
                    )
            if not self.winfo_exists():
                return
            self.go_btn.state(["!disabled"])
            if isinstance(reports, BaseException):
                self._show(T("讀取來源失敗，未寫入：{e}", e=brief(reports)))
                return
            lines = [
                T("Node {n}：已按緊急停止，未寫入", n=r["node"]) if r.get("stopped") else report_text(r)
                for r in reports
            ]
            self._show("\n\n".join(lines))

        self.app.worker.submit(job, done, done)
