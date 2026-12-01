"""MIT control of several axes at once (user 2026-11-17). One MitStreamer per axis; any axis that stops
streaming, trips its watchdog, loses fresh feedback or reports an error disables the whole group."""

import math
import tkinter as tk
from tkinter import messagebox, ttk
from typing import NamedTuple

from dexmart.errors import SafetyError

from . import detect, log, theme
from .i18n import T
from .pages import MitPage, snap_value
from .worker import JobCancelled, MitStreamer, brief, describe

MAX_AGE = 0.1  # s: feedback older than this (or 3 frame periods at a low rate) disables the group
BUS_LOAD_MAX = 0.5  # share of the bitrate: N axes x (command + feedback) x ~125 bit per frame


class MitTarget(NamedTuple):
    pos: float
    vel: float
    kp: float
    kd: float
    tau: float


KEYS = MitTarget._fields
_FIELDS = {f[0]: f for f in MitPage.FIELDS}
TAU_SLIDER_MAX = 5.0  # Nm: the slider never goes past the field range or the model's peak torque


def _stop_streams(group) -> None:
    """Stop every streamer of group; one that fails is logged and skips neither the others nor the FD after."""
    for n, (_m, s) in group.items():
        try:
            s.stop()
        except Exception as exc:
            log.error("mit group: stream stop failed", node=n, detail=f"{type(exc).__name__}: {exc}")


class MitGroupPage(ttk.Frame):
    def __init__(self, master, app):
        super().__init__(master, padding=10)
        self.app = app
        top = ttk.Frame(self)
        top.pack(fill="x")
        tk.Button(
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
        ttk.Button(top, text=T("送出目標"), command=self.send_targets).pack(side="left")
        self.note = ttk.Label(self, text="", foreground=theme.DANGER, wraplength=640)
        self.note.pack(fill="x", pady=(6, 0))  # refusals land here too: the status bar is under this window
        self.table = ttk.Frame(self)
        self.table.pack(fill="x", pady=(10, 0))
        self.rows: dict[int, dict] = {}
        self.selected = tk.IntVar(value=0)  # the node the sliders drive; 0 while there are no rows
        self._syncing = False  # Scale.set runs its command: a sync from the field must not write back
        self._enabling = False  # FCs still going out: the trip check skips axes not yet streaming
        self._build_sliders()
        self.selected.trace_add("write", lambda *_a: self._show_selected())
        self.group: dict[int, tuple] = {}  # node -> (motor, streamer) while enabled or enabling
        self._job = False  # an Enable job is queued or running; cleared only by its done
        self._gen = 0  # raised by Disable and the e-stop: a running Enable job undoes itself
        self._held: dict[int, float] = {}
        self._max_age = MAX_AGE
        self.after(100, self._tick)

    # ------------------------------------------------------------------ sliders
    def _build_sliders(self):
        self.panel = ttk.LabelFrame(self, text=T("拉桿：—"), padding=10)
        self.panel.pack(fill="x", pady=10)
        self.scales: dict[str, ttk.Scale] = {}
        self._range_labels: dict[str, tuple[ttk.Label, ttk.Label]] = {}
        for r, k in enumerate(KEYS):
            _key, label, lo, hi, _init, digits, step = _FIELDS[k]
            ttk.Label(self.panel, text=T(label), width=14).grid(row=r, column=0, sticky="w", pady=3)
            lo_label = ttk.Label(self.panel, text=f"{lo:g}", style="Muted.TLabel")
            lo_label.grid(row=r, column=1, sticky="e")
            scale = ttk.Scale(  # no keyboard focus: Tab would land on it and End jumps to the range end
                self.panel, from_=lo, to=hi, command=self._slid(k, step, digits), takefocus=False
            )
            scale.grid(row=r, column=2, sticky="ew", padx=6)
            hi_label = ttk.Label(self.panel, text=f"{hi:g}", style="Muted.TLabel")
            hi_label.grid(row=r, column=3, sticky="w")
            self.scales[k] = scale
            self._range_labels[k] = (lo_label, hi_label)
        self.panel.columnconfigure(2, weight=1)
        self._show_selected()

    def _slider_range(self, k: str, m) -> tuple[float, float]:
        _key, _label, lo, hi, *_ = _FIELDS[k]
        if k == "tau":
            limit = min(TAU_SLIDER_MAX, m.model.peak_torque_nm)
            return -limit, limit
        return lo, hi

    def _show_selected(self):
        """Title, ranges and positions of the sliders for the selected row; all disabled without one."""
        n = self.selected.get()
        controller = self.app.controller
        m = controller.motors.get(n) if controller and n in self.rows else None
        self.panel.configure(
            text=T("拉桿：Node {n}　{model}", n=n, model=m.model.name) if m is not None else T("拉桿：—")
        )
        for k, scale in self.scales.items():
            lo_label, hi_label = self._range_labels[k]
            if m is None:
                lo_label.configure(text="—")
                hi_label.configure(text="—")
                scale.state(["disabled"])
                continue
            lo, hi = self._slider_range(k, m)
            scale.state(["!disabled"])  # enabled for _follow: Scale.set is ignored while disabled
            scale.configure(from_=lo, to=hi)
            lo_label.configure(text=f"{lo:g}")
            hi_label.configure(text=f"{hi:g}")
            self._follow(n, k)
            if self._enabling:  # a drag now would change the field but not the stream: Enable sets targets
                scale.state(["disabled"])

    def _follow(self, n: int, k: str):
        """The field of row n changed: the scale follows when n is selected and the text is a number.
        A value outside the scale shows at its end; the field is never written back."""
        if n != self.selected.get() or n not in self.rows:
            return
        try:
            value = float(self.rows[n][k].get())
        except ValueError:
            return
        if not math.isfinite(value):
            return
        self._syncing = True
        try:
            self.scales[k].set(value)
        finally:
            self._syncing = False

    def _slid(self, k: str, step: float, digits: int):
        """Scale callback for a drag: snap to the step, write the selected row's field, push that axis."""

        def snap(value):
            n = self.selected.get()
            if self._syncing or n not in self.rows:
                return
            scale = self.scales[k]  # its range follows the selected motor (tau)
            snapped = snap_value(
                float(value), step, digits, float(scale.cget("from")), float(scale.cget("to"))
            )
            self.rows[n][k].set(f"{snapped:g}")
            self.push(n)

        return snap

    # ------------------------------------------------------------------ rows
    def _build_rows(self):
        keep = self.selected.get()
        for w in self.table.winfo_children():
            w.destroy()
        self.rows = {}
        heads = ("", "Node", T("型號"), T("狀態"), *(T(_FIELDS[k][1]) for k in KEYS))
        for c, text in enumerate(heads):
            ttk.Label(self.table, text=text).grid(row=0, column=c, sticky="w", padx=3)
        controller = self.app.controller
        motors = controller.motors if controller else {}
        nodes = [n for n in sorted(motors) if n in self.app.online and motors[n].mit_capable]
        for r, n in enumerate(nodes, start=1):
            m = motors[n]
            row = {"on": tk.BooleanVar(value=False), "state": tk.StringVar(value="—")}
            row.update({k: tk.StringVar(value=f"{_FIELDS[k][4]:g}") for k in KEYS})
            ttk.Checkbutton(self.table, variable=row["on"]).grid(row=r, column=0)
            ttk.Radiobutton(self.table, text=str(n), variable=self.selected, value=n).grid(
                row=r, column=1, sticky="w", padx=3
            )
            ttk.Label(self.table, text=m.model.name).grid(row=r, column=2, sticky="w", padx=3)
            ttk.Label(self.table, textvariable=row["state"], width=16).grid(
                row=r, column=3, sticky="w", padx=3
            )
            for c, k in enumerate(KEYS, start=4):
                entry = ttk.Entry(self.table, textvariable=row[k], width=9)
                entry.grid(row=r, column=c, padx=3, pady=2)
                entry.bind("<Return>", lambda _e, n=n: self.push(n))
                row[k].trace_add("write", lambda *_a, n=n, k=k: self._follow(n, k))
            self.rows[n] = row
        self.selected.set(keep if keep in self.rows else (nodes[0] if nodes else 0))

    def on_connected(self, _motor):
        if not self.active():
            self._build_rows()

    def on_disconnected(self):
        self._stop_group(self.group)
        self._build_rows()

    # ------------------------------------------------------------------ state
    def active(self) -> bool:
        return self._job or self._enabling or bool(self.group)

    def holds(self, m) -> bool:
        return m is not None and m.node in self.group and self.group[m.node][0] is m

    def _targets(self, n: int, m) -> MitTarget:
        """A value of row n outside the MitPage range, or |tau| above the model's peak torque, is refused
        (ValueError), never clipped. The held position passes outside the range."""
        out = []
        for k in KEYS:
            _key, label, lo, hi, *_ = _FIELDS[k]
            text = self.rows[n][k].get()
            try:
                value = float(text)
            except ValueError:
                raise ValueError(f"Node {n}: " + T("{name} 不是數字，未送出", name=T(label))) from None
            if not lo <= value <= hi and (k, value) != ("pos", self._held.get(n)):
                raise ValueError(
                    f"Node {n}: "
                    + T(
                        "{name} = {v} 超出 {lo} ~ {hi}，未送出",
                        name=T(label),
                        v=f"{value:g}",
                        lo=f"{lo:g}",
                        hi=f"{hi:g}",
                    )
                )
            out.append(value)
        target = MitTarget(*out)
        if abs(target.tau) > m.model.peak_torque_nm:
            raise ValueError(
                f"Node {n}: "
                + T(
                    "前饋力矩 {v} Nm 超過 {model} 峰值力矩 {p} Nm，未送出",
                    v=f"{target.tau:g}",
                    model=m.model.name,
                    p=m.model.peak_torque_nm,
                )
            )
        return target

    def _bitrate(self) -> int:
        """SocketCAN keeps the bitrate `ip link` set (not the dialog's); unreadable counts as the slowest.
        The live connection's settings count, not the dialog's: the dialog may be edited while connected."""
        # set by App.connect; absent before the first connection
        s = getattr(self.app, "connected_with", None)
        if s is None:
            s = self.app.settings
        if s.get("backend") == "socketcan":
            return detect.can_bitrate(detect.normalize_channel("socketcan", str(s["channel"]))) or min(
                theme.BITRATES
            )
        return s.get("bitrate", 1_000_000)

    def bus_refusal(self, new_hz: float) -> str:
        """Why new_hz more MIT frames per second would push the bus over BUS_LOAD_MAX (command + feedback,
        ~125 bit each), counting the group's and the single window's running streams; "" when it fits."""
        s = self.app.mit.page.streamer
        hz = new_hz + sum(st.rate_hz for _m, st in self.group.values())
        hz += s.rate_hz if s is not None and self.app.mit.page.active() else 0  # an Enable job counts too
        if hz * 2 * 125 / self._bitrate() > BUS_LOAD_MAX:
            return T("MIT 合計 {r} Hz 會超過 CAN 匯流排負載 50%，未送出", r=f"{hz:g}")
        return ""

    def _refuse(self, text: str) -> None:
        log.info("mit group refused", reason=text)
        self.note.configure(text=text)
        self.app.warn(T("MIT 多軸控制"), text, parent=self)

    def _stopping_refusal(self) -> str:
        return T("已按停止，未送出") if self.app.stopping() else ""

    def _held_refusal(self, motors: dict) -> str:
        """The refusal for the first picked axis that another window controls now; "" when none is held."""
        for n, m in motors.items():
            holder = self.app.control_holder(m)
            if holder:
                return T("Node {n} 由 {w} 控制中，請先停止。", n=n, w=holder.value)
        return ""

    # ------------------------------------------------------------------ actions
    def enable(self):
        controller = self.app.controller
        if controller is None or self.active():
            return
        picked = [n for n, row in self.rows.items() if row["on"].get()]
        if not picked:
            self._refuse(T("請勾選要控制的軸"))
            return
        motors = {n: controller.motors[n] for n in picked}
        refusal = self._held_refusal(motors) or self._stopping_refusal()
        if refusal:
            self._refuse(refusal)
            return
        try:
            targets = {n: self._targets(n, m) for n, m in motors.items()}
        except ValueError as exc:
            self._refuse(str(exc))
            return
        rate = self.app.mit.page._rate()
        refusal = self.bus_refusal(rate * len(motors))
        if refusal:
            self._refuse(refusal)
            return
        lines = [
            f"Node {n}　{m.model.name}　Kp {targets[n].kp:g}　Kd {targets[n].kd:g}　tau {targets[n].tau:g} Nm"
            for n, m in motors.items()
        ]
        text = T(
            "馬達會激磁並出力，請確認軸周圍淨空。\n\n以下各軸送出 FC 並開始連續送出 MIT，目標位置先設成各軸目前位置："
        )
        # model_note is "" unless the model came from the dialog; each warning comes before the text
        notes = "".join(self.app.model_note(m) for m in motors.values())
        gen = self.app.stop_gen
        answer = self.app.confirm("Enable", notes + text + "\n" + "\n".join(lines), name=False)
        for n, m in motors.items():  # App.confirm logs one motor; this box lists all of them
            log.info(
                "confirm",
                what="Enable",
                node=n,
                model=m.model.name,
                source=self.app.model_source.get(n, "dialog"),
                answer=answer,
            )
        if not answer:
            return
        if self.app.stop_gen != gen:  # Esc while the box was open: a stop outranks the yes
            log.info("mit group enable cancelled by a stop during the confirm")
            self.app.stop_written_net_io(list(motors.values()))
            return
        refusal = self._held_refusal(motors) or self._stopping_refusal()  # an axis taken or a stop meanwhile
        if refusal:
            self._refuse(refusal)
            return
        self.note.configure(text="")
        self._max_age = max(MAX_AGE, 3 / rate)
        for n in motors:
            log.info("mit group confirm", node=n, kp=targets[n].kp, kd=targets[n].kd, tau=targets[n].tau)
        self.group = {
            n: (m, MitStreamer(m, rate)) for n, m in motors.items()
        }  # on the Tk thread: stops reach it
        group, own = self.group, self._gen
        self._enabling = self._job = True
        self._show_selected()
        self.app.mit.page._enabled_gen = None  # an earlier single-axis Enable is not reused after the group

        def cancelled():
            return self.app.stop_gen != gen or self._gen != own

        axes = [m for m, _s in group.values()]
        pended: list = []

        def pend():
            pended.append(axes)
            self.app.pend_net_io_stops(axes)

        def go():
            for m, _s in group.values():  # every check before the first FC: one refusal sends nothing
                if cancelled():
                    pend()
                    raise JobCancelled()
                m.prepare()
            held = {}
            started = {}  # node -> (motor, streamer) of the axes this job has started
            for n, (m, s) in group.items():  # one axis at a time, so no armed watchdog waits for another
                if cancelled():
                    break
                for sn, (sm, ss) in started.items():  # a failed axis stops the job before the next FC
                    if ss.error is not None:
                        raise SafetyError(f"Node {sn}: {brief(ss.error)}")
                    if sm.watchdog_tripped:
                        raise SafetyError(f"Node {sn}: " + T("看門狗已送 FD"))
                seq = m.state.seq if m.state else 0
                m.enable()
                log.info("mit group enable", node=n)
                pos = m.wait_state(0.3, after_seq=seq).pos
                s.set_target(*targets[n]._replace(pos=pos, vel=0.0))
                s.start()
                started[n] = (m, s)
                held[n] = round(pos, 4)
            if cancelled():  # a stop landed during the FCs: undo here, not only in done
                pend()
                for m, s in group.values():
                    s.stop()
                    m.disable()
                raise JobCancelled()
            return held

        def done(result):
            self._job = self._enabling = False
            if isinstance(result, BaseException):  # FD to the whole group again: harmless after a stop
                if not pended:
                    pend()
                try:
                    self._stop_group(group)
                finally:
                    try:
                        self.app.stop_written_net_io(axes)
                    finally:
                        self.app.end_net_io_stops(axes)
                if not isinstance(result, JobCancelled):
                    log.error("mit group enable failed", error=brief(result))
                    self.after(0, lambda: self.app.warn("Enable", describe(result), parent=self))
                self._show_selected()
                return
            self._held.update(result)
            for n, pos in result.items():
                self.rows[n]["pos"].set(f"{pos:g}")
                self.rows[n]["vel"].set("0")
            self._show_selected()

        self.app.worker.submit(go, done, done)

    def push(self, n: int):
        """Send row n's targets to its streamer now; a refused value keeps the last target on the stream."""
        if self._enabling or n not in self.group or n not in self.rows:
            return
        m, s = self.group[n]
        try:
            target = self._targets(n, m)
        except ValueError as exc:
            self._refuse(str(exc))
            return
        self.note.configure(text="")
        s.set_target(*target)

    def send_targets(self):
        if self._enabling:  # rows still hold the old positions until every axis is enabled
            return
        try:
            targets = {n: self._targets(n, m) for n, (m, _s) in self.group.items()}
        except ValueError as exc:
            self._refuse(str(exc))
            return
        self.note.configure(text="")
        for n, (_m, s) in self.group.items():
            s.set_target(*targets[n])

    def stop_streams(self):
        """E-stop: the caller already sent FD to every motor."""
        self._gen += 1
        self._enabling = False
        group, self.group = self.group, {}
        _stop_streams(group)

    def disable(self):
        group = self.group
        motors = [m for m, _s in group.values()]
        for m in motors or [None]:
            self.app.count_stop(m)
        self._stop_group(group)
        self.app.stop_written_net_io(motors)

    def _stop_group(self, group):
        """Streams stop, then FD to every axis of the group, on the Tk thread (disable() is lock-free)."""
        self._gen += 1
        if group is self.group:
            self.group = {}
        _stop_streams(group)
        failed = []
        live = self.app.controller.motors if self.app.controller is not None else {}
        for n, (m, _s) in group.items():
            if live.get(n) is not m:
                continue
            try:
                m.disable()
                log.info("mit group disable", node=n)
            except Exception as exc:
                log.error("mit group disable: FD not sent", node=n, detail=f"{type(exc).__name__}: {exc}")
                failed.append(f"Node {n}: {exc}")
        if failed:
            self.after(
                0,
                lambda: messagebox.showerror(
                    "MIT",
                    T("停止命令沒有送出，請立即切斷馬達電源！\n（FD 送出失敗：{e}）", e="; ".join(failed)),
                    parent=self,
                ),
            )

    def _tick(self):
        if self.group:
            reason = None
            for n, (m, s) in self.group.items():
                if self._enabling and not s.running and s.error is None and s.sent == 0:
                    continue  # never started yet (go() starts it after the FC); one that died is checked
                try:
                    if s.error is not None:
                        raise SafetyError(brief(s.error))
                    if m.watchdog_tripped:
                        raise SafetyError(T("看門狗已送 FD"))
                    m.fresh_state(self._max_age)
                except Exception as exc:
                    reason = f"Node {n}: {brief(exc)}"
                    break
            if reason is not None:
                log.error("mit group tripped", reason=reason)
                self.disable()
                self.note.configure(text=T("全部軸已 Disable：{e}", e=reason))
                self.after(
                    0,
                    lambda: self.app.warn(
                        T("MIT 多軸控制"), T("全部軸已 Disable：{e}", e=reason), parent=self
                    ),
                )
        for n, row in self.rows.items():
            m = self.app.controller.motors.get(n) if self.app.controller else None
            s = m.state if m is not None else None
            mark = "● " if n in self.group else ""
            row["state"].set(mark + (f"{s.pos:+.4f}" if s is not None else "—"))
        self.after(100, self._tick)


class MitGroupWindow(theme.ShownToplevel):
    """Hidden until opened; closing it disables the group."""

    can_only = True

    def __init__(self, app):
        super().__init__(app)
        self.title(T("MIT 多軸控制"))
        self.configure(background=theme.BG)
        self.page = MitGroupPage(self, app)
        self.page.pack(fill="both", expand=True)
        self.protocol("WM_DELETE_WINDOW", self._close)
        self.withdraw()

    def show(self):
        app = self.page.app
        if app.refuse_beside_minimaster(
            T("MIT 多軸控制"), app.controller.motors.values() if app.controller else ()
        ):
            return
        if not self.page.active():
            self.page._build_rows()  # nodes that came online since
        self.deiconify()
        self.lift()
        theme.keep_content_size(self)

    def active(self) -> bool:
        return self.page.active()

    def _close(self):
        if self.page.active():
            self.page.disable()
        self.withdraw()

    def on_connected(self, motor):
        if not self.master.controller.can_frames:
            self._close()
        self.page.on_connected(motor)

    def on_disconnected(self):
        self.page.on_disconnected()
